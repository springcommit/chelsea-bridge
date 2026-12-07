import asyncio
import ctypes
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from gi.repository import GLib, GObject

from ..core.media_paths import LIBRARIES, library_folders

JELLYFIN = os.environ.get("CHELSEA_JELLYFIN", "/app/lib/jellyfin/jellyfin")
FFMPEG = os.environ.get("CHELSEA_FFMPEG", "/app/bin/ffmpeg")
ADMIN_NAME = "chelsea"
CLIENT = 'MediaBrowser Client="Chelsea", Device="Chelsea", DeviceId="{device}", Version="1.0"'
READY_TIMEOUT_S = 120
STOP_TIMEOUT_S = 10
SET_PARENT_DEATH_SIGNAL = 1

NETWORK_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<NetworkConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <InternalHttpPort>{port}</InternalHttpPort>
  <PublicHttpPort>{port}</PublicHttpPort>
  <LocalNetworkAddresses>
    <string>127.0.0.1</string>
  </LocalNetworkAddresses>
  <EnableRemoteAccess>false</EnableRemoteAccess>
  <AutoDiscovery>false</AutoDiscovery>
  <EnableUPnP>false</EnableUPnP>
  <EnableIPv6>false</EnableIPv6>
</NetworkConfiguration>
"""


def free_port() -> int:
    with socket.socket() as finder:
        finder.bind(("127.0.0.1", 0))
        return finder.getsockname()[1]


def stop_when_chelsea_dies():
    ctypes.CDLL("libc.so.6").prctl(SET_PARENT_DEATH_SIGNAL, signal.SIGTERM)


def process_options() -> dict:
    if sys.platform == "linux":
        return {"preexec_fn": stop_when_chelsea_dies}
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


class JellyfinServer(GObject.Object):
    __gtype_name__ = "ChelseaJellyfinServer"

    serverRunning = GObject.Property(type=bool, default=False)
    serverStarting = GObject.Property(type=bool, default=False)

    def __init__(self, http: httpx.AsyncClient, realtime_monitor,
                 data_folder: Path | None = None, cache_folder: Path | None = None):
        super().__init__()
        self.http = http
        self.realtime_monitor = realtime_monitor
        self.process = None
        self.log = None
        self.url = ""
        self.admin_token = ""
        self.data_folder = data_folder or (Path(GLib.get_user_data_dir()) / "chelsea" / "jellyfin")
        self.cache_folder = cache_folder or (Path(GLib.get_user_cache_dir()) / "chelsea" / "jellyfin")
        self.passwords_path = self.data_folder / "passwords.json"

    @property
    def available(self) -> bool:
        return os.path.exists(JELLYFIN)

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def load_password(self, name: str) -> str:
        try:
            return json.loads(self.passwords_path.read_text()).get(name, "")
        except (FileNotFoundError, ValueError):
            return ""

    def save_password(self, name: str, password: str):
        try:
            passwords = json.loads(self.passwords_path.read_text())
        except (FileNotFoundError, ValueError):
            passwords = {}
        passwords[name] = password
        self.passwords_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.passwords_path.with_suffix(".tmp")
        temporary.touch(mode=0o600)
        temporary.chmod(0o600)
        temporary.write_text(json.dumps(passwords))
        temporary.replace(self.passwords_path)

    def headers(self, token: str = "", device: str = "chelsea") -> dict:
        value = CLIENT.format(device=device)
        if token:
            value += f', Token="{token}"'
        return {"Authorization": value}

    async def send_request(self, method: str, path: str, token: str = "", **options):
        response = await self.http.request(method, self.url + path, headers=self.headers(token), **options)
        response.raise_for_status()
        if response.content and "json" in response.headers.get("Content-Type", ""):
            return response.json()
        return None

    async def start_instance(self, download_folder: Path) -> bool:
        if not self.available or self.running:
            return False
        self.serverStarting = True
        try:
            await self.start_server(download_folder)
            return True
        finally:
            self.serverStarting = False

    async def start_server(self, download_folder: Path):
        await self.launch()
        await self.finish_first_run()
        try:
            admin = await self.sign_in(ADMIN_NAME, self.load_password(ADMIN_NAME))
        except httpx.HTTPStatusError:
            print("[chelsea] the jellyfin admin password was lost, setting jellyfin up again")
            self.terminate_instance()
            shutil.rmtree(self.data_folder)
            await self.launch()
            await self.finish_first_run()
            admin = await self.sign_in(ADMIN_NAME, self.load_password(ADMIN_NAME))
        self.admin_token = admin["AccessToken"]
        await self.add_libraries(download_folder)
        self.serverRunning = True
        print("[chelsea] jellyfin is ready")

    async def launch(self):
        config_folder = self.data_folder / "config"
        log_folder = self.cache_folder / "log"
        for folder in (self.data_folder, config_folder, self.cache_folder, log_folder):
            folder.mkdir(parents=True, exist_ok=True)

        port = free_port()
        (config_folder / "network.xml").write_text(NETWORK_CONFIG.format(port=port))
        self.url = f"http://127.0.0.1:{port}"
        self.log = open(log_folder / "chelsea.log", "ab")
        self.process = subprocess.Popen([
            JELLYFIN,
            "--datadir", str(self.data_folder / "data"),
            "--configdir", str(config_folder),
            "--cachedir", str(self.cache_folder),
            "--logdir", str(log_folder),
            "--ffmpeg", FFMPEG,
            "--nowebclient",
        ], stdout=self.log, stderr=subprocess.STDOUT, **process_options())
        print(f"[chelsea] jellyfin starting on {self.url}")
        await self.wait_until_healthy()

    async def wait_until_healthy(self):
        deadline = time.monotonic() + READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if not self.running:
                raise RuntimeError("Jellyfin stopped while starting")
            try:
                response = await self.http.get(self.url + "/health")
                if response.text == "Healthy":
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
        raise RuntimeError("Jellyfin did not start in time")

    async def finish_first_run(self):
        info = await self.send_request("GET", "/System/Info/Public")
        if info.get("StartupWizardCompleted"):
            return
        password = secrets.token_urlsafe(24)
        await self.send_request("POST", "/Startup/Configuration", json={
            "UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"})
        await self.send_request("GET", "/Startup/User")
        await self.send_request("POST", "/Startup/User", json={"Name": ADMIN_NAME, "Password": password})
        self.save_password(ADMIN_NAME, password)
        await self.send_request("POST", "/Startup/RemoteAccess", json={"EnableRemoteAccess": False})
        await self.send_request("POST", "/Startup/Complete")

    async def sign_in(self, name: str, password: str) -> dict:
        response = await self.http.post(self.url + "/Users/AuthenticateByName",
                                        headers=self.headers(device=name),
                                        json={"Username": name, "Pw": password})
        response.raise_for_status()
        return response.json()

    async def add_libraries(self, download_folder: Path):
        existing = {}
        for library in await self.send_request("GET", "/Library/VirtualFolders", self.admin_token):
            existing[library["Name"]] = library.get("Locations", [])
        folders = library_folders(download_folder)
        for name, kind in LIBRARIES:
            folder = folders[name]
            folder.mkdir(parents=True, exist_ok=True)
            if existing.get(name) == [str(folder)]:
                continue
            if name in existing:
                await self.send_request("DELETE", "/Library/VirtualFolders", self.admin_token, params={"name": name})
            await self.send_request("POST", "/Library/VirtualFolders", self.admin_token,
                                    params={"name": name, "collectionType": kind, "paths": str(folder),
                                            "refreshLibrary": "true"},
                                    json={"LibraryOptions": {}})
        await self.update_library_options()

    async def update_library_options(self):
        realtime = bool(self.realtime_monitor())
        for library in await self.send_request("GET", "/Library/VirtualFolders", self.admin_token):
            options = library.get("LibraryOptions") or {}
            if options.get("EnableRealtimeMonitor") == realtime:
                continue
            options["EnableRealtimeMonitor"] = realtime
            await self.send_request("POST", "/Library/VirtualFolders/LibraryOptions", self.admin_token,
                                    json={"Id": library["ItemId"], "LibraryOptions": options})

    async def trigger_refresh(self):
        await self.send_request("POST", "/Library/Refresh", self.admin_token)

    def terminate_instance(self):
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None
        if self.log is not None:
            self.log.close()
            self.log = None
        self.serverRunning = False

    async def sign_in_profile(self, profile_id: str) -> tuple[str, str]:
        name = f"profile-{profile_id}"
        password = self.load_password(name)
        users = {user["Name"]: user["Id"] for user in await self.send_request("GET", "/Users", self.admin_token)}
        if name not in users:
            password = secrets.token_urlsafe(24)
            await self.send_request("POST", "/Users/New", self.admin_token, json={"Name": name, "Password": password})
            self.save_password(name, password)
        elif not password:
            password = secrets.token_urlsafe(24)
            await self.send_request("POST", f"/Users/{users[name]}/Password", self.admin_token,
                                    json={"NewPw": password})
            self.save_password(name, password)
        data = await self.sign_in(name, password)
        return data["User"]["Id"], data["AccessToken"]
