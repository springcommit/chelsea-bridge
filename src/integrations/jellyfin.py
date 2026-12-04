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
from datetime import datetime, timezone
from gettext import gettext as _
from pathlib import Path

import httpx
from gi.repository import Gio, GLib, GObject

from ..media_paths import LIBRARIES, clean_title, library_folders
from . import models
from .integration import Integration

ID_PREFIX = "jellyfin:"
JELLYFIN = os.environ.get("CHELSEA_JELLYFIN", "/app/lib/jellyfin/jellyfin")
FFMPEG = os.environ.get("CHELSEA_FFMPEG", "/app/bin/ffmpeg")
ADMIN_NAME = "chelsea"
CLIENT = 'MediaBrowser Client="Chelsea", Device="Chelsea", DeviceId="{device}", Version="1.0"'
READY_TIMEOUT_S = 120
STOP_TIMEOUT_S = 10
SCAN_WAIT_S = 5
SET_PARENT_DEATH_SIGNAL = 1
TICKS_PER_MS = 10_000
TICKS_PER_MINUTE = 600_000_000
PAGE_SIZE = 50
SIMILAR_LIMIT = 12
WATCHED_SHARE = 0.9
ITEM_FIELDS = "Overview,Genres,ProviderIds,People,Path,DateCreated"
MEDIA_TYPES = {"Movie": "movie", "Series": "series"}
MODEL_CLASSES = {
    "Meta": models.Meta,
    "Video": models.Video,
    "LibraryItem": models.LibraryItem,
}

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


def is_jellyfin(item_id: str) -> bool:
    return item_id.startswith(ID_PREFIX)


def chelsea_id(server_item_id: str) -> str:
    return ID_PREFIX + server_item_id


def server_id(item_id: str) -> str:
    return item_id.removeprefix(ID_PREFIX)


def to_ms(ticks) -> int:
    return int(ticks or 0) // TICKS_PER_MS


def searchable_text(meta: models.Meta) -> str:
    people = list(meta.cast or []) + list(meta.directors or [])
    return " ".join([meta.name] + people).lower()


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


class Jellyfin(Integration):
    __gtype_name__ = 'ChelseaJellyfin'

    name = "jellyfin"
    display_name = "Jellyfin"

    serverRunning = GObject.Property(type=bool, default=False)
    serverStarting = GObject.Property(type=bool, default=False)
    catalog_revision = GObject.Property(type=int, default=0)

    def __init__(self, images, settings):
        super().__init__(images)
        self.settings = settings
        self.process = None
        self.log = None
        self.url = ""
        self.admin_token = ""
        self.profile = None
        self.user_id = ""
        self.token = ""
        self.http = httpx.AsyncClient(timeout=30)
        self.library_items = {}
        self.next_up = []
        self.paths = {}
        self.titles = None
        self.progress = None
        self.source = models.Addon(id="jellyfin", name=_("Downloaded"))
        self.data_folder = Path(GLib.get_user_data_dir()) / "chelsea" / "jellyfin"
        self.cache_folder = Path(GLib.get_user_cache_dir()) / "chelsea" / "jellyfin"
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
        self.passwords_path.touch(mode=0o600)
        self.passwords_path.write_text(json.dumps(passwords))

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

    async def start_instance(self, download_folder: Path):
        if not self.available or self.running:
            return
        self.serverStarting = True
        try:
            await self.start_server(download_folder)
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
        await self.connect_profile()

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
        realtime = self.settings.get_boolean("jellyfin-realtime-monitor")
        for library in await self.send_request("GET", "/Library/VirtualFolders", self.admin_token):
            options = library.get("LibraryOptions") or {}
            if options.get("EnableRealtimeMonitor") == realtime:
                continue
            options["EnableRealtimeMonitor"] = realtime
            await self.send_request("POST", "/Library/VirtualFolders/LibraryOptions", self.admin_token,
                                    json={"Id": library["ItemId"], "LibraryOptions": options})

    async def add_downloads(self, download_folder: Path):
        if not self.serverRunning:
            await self.start_instance(download_folder)
        else:
            await self.send_request("POST", "/Library/Refresh", self.admin_token)
        await asyncio.sleep(SCAN_WAIT_S)
        await self.refresh()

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

    async def connect_profile(self):
        if not self.serverRunning or self.profile is None:
            return
        self.user_id, self.token = await self.sign_in_profile(self.profile["id"])
        await self.refresh()

    def useProfile(self, profile: dict):
        self.ready = False
        self.profile = profile
        self.user_id = ""
        self.token = ""
        self.library_items = {}
        self.next_up = []
        self.titles = None
        self.progress = None
        self.replace(self.library, [])
        self.catalog_revision += 1
        self.library_revision += 1

    async def start(self):
        await self.connect_profile()
        self.ready = True

    async def get(self, path: str, **params):
        return await self.send_request("GET", path, self.token, params=params)

    async def post(self, path: str, body: dict):
        await self.send_request("POST", path, self.token, json=body)

    def modelFor(self, item_type: str, item_id):
        key = (item_type, item_id)
        if key not in self.loaded_models:
            self.loaded_models[key] = MODEL_CLASSES[item_type]()
        return self.loaded_models[key]

    def imageUrl(self, item: dict, kind: str) -> str:
        if kind == "Backdrop":
            found = bool(item.get("BackdropImageTags"))
        else:
            found = kind in (item.get("ImageTags") or {})
        return f"{self.url}/Items/{item['Id']}/Images/{kind}" if found else ""

    def makeMeta(self, item: dict) -> models.Meta:
        meta_type = MEDIA_TYPES.get(item.get("Type"), "movie")
        meta = self.modelFor("Meta", (meta_type, chelsea_id(item["Id"])))
        people = item.get("People") or []
        runtime = item.get("RunTimeTicks") or 0
        rating = item.get("CommunityRating")
        meta.update_data(
            id=chelsea_id(item["Id"]),
            type=meta_type,
            name=clean_title(item.get("Name")),
            poster=self.imageUrl(item, "Primary"),
            background=self.imageUrl(item, "Backdrop"),
            logo=self.imageUrl(item, "Logo"),
            description=item.get("Overview") or "",
            release_info=str(item.get("ProductionYear") or ""),
            runtime=_("{} min").format(runtime // TICKS_PER_MINUTE) if runtime >= TICKS_PER_MINUTE else "",
            imdb_rating=f"{rating:.1f}" if rating else "",
            genres=item.get("Genres") or [],
            cast=[person["Name"] for person in people if person.get("Type") == "Actor"],
            directors=[person["Name"] for person in people if person.get("Type") == "Director"],
            imdb_id=(item.get("ProviderIds") or {}).get("Imdb", ""),
            in_library=True,
        )
        if item.get("Path"):
            self.paths[meta.id] = item["Path"]
        return meta

    def makeLibraryItem(self, item: dict, meta: models.Meta) -> models.LibraryItem:
        library_item = self.modelFor("LibraryItem", meta.id)
        user_data = item.get("UserData") or {}
        library_item.update_data(
            id=meta.id,
            type=meta.type,
            name=meta.name,
            poster=meta.poster,
            added_at=item.get("DateCreated") or "",
            modified_at=item.get("DateCreated") or "",
            imdb_id=(item.get("ProviderIds") or {}).get("Imdb", ""),
            meta=meta,
        )
        if meta.type == "movie":
            library_item.update_data(
                time_offset=to_ms(user_data.get("PlaybackPositionTicks")),
                duration=to_ms(item.get("RunTimeTicks")),
                last_watched=user_data.get("LastPlayedDate") or "",
            )
        else:
            library_item.update_data(video_id="", time_offset=0, duration=0, last_watched="")
        return library_item

    def fillVideos(self, meta: models.Meta, episodes: list):
        videos = []
        for episode in episodes:
            video = self.modelFor("Video", chelsea_id(episode["Id"]))
            user_data = episode.get("UserData") or {}
            video.update_data(
                id=chelsea_id(episode["Id"]),
                meta_id=meta.id,
                title=episode.get("Name") or "",
                season=episode.get("ParentIndexNumber") or 0,
                episode=episode.get("IndexNumber") or 0,
                released=(episode.get("PremiereDate") or "")[:10],
                overview=episode.get("Overview") or "",
                thumbnail=self.imageUrl(episode, "Primary"),
                progress=min(1.0, (user_data.get("PlayedPercentage") or 0) / 100),
                watched=bool(user_data.get("Played")),
            )
            if episode.get("Path"):
                self.paths[video.id] = episode["Path"]
            videos.append(video)
        videos.sort(key=lambda video: (video.season == 0, video.season, video.episode))
        self.replace(meta.videos, videos)

    async def refresh(self):
        if not self.token:
            return
        found = await self.get("/Items", userId=self.user_id, Recursive="true",
                               IncludeItemTypes="Movie,Series", Fields=ITEM_FIELDS)
        resumed = await self.get("/UserItems/Resume", userId=self.user_id, MediaTypes="Video",
                                 Fields="Path")
        items = {}
        for item in found.get("Items", []):
            meta = self.makeMeta(item)
            items[meta.id] = self.makeLibraryItem(item, meta)
        for episode in resumed.get("Items", []):
            series = items.get(chelsea_id(episode.get("SeriesId") or ""))
            if series is None or series.last_watched:
                continue
            user_data = episode.get("UserData") or {}
            series.update_data(
                video_id=chelsea_id(episode["Id"]),
                time_offset=to_ms(user_data.get("PlaybackPositionTicks")),
                duration=to_ms(episode.get("RunTimeTicks")),
                last_watched=user_data.get("LastPlayedDate") or "",
            )
        self.next_up = []
        upcoming = await self.get("/Shows/NextUp", userId=self.user_id, Fields="Path")
        for episode in upcoming.get("Items", []):
            series = items.get(chelsea_id(episode.get("SeriesId") or ""))
            if series is None or series.time_offset > 0:
                continue
            series.video_id = chelsea_id(episode["Id"])
            self.next_up.append(series)
        for item in items.values():
            item.meta.update_data(progress=item.progress)
        titles = [(item.id, item.name, item.poster, item.added_at, tuple(item.meta.genres or []))
                  for item in items.values()]
        progress = [(item.id, item.video_id, item.time_offset, item.duration, item.last_watched)
                    for item in items.values()] + [item.id for item in self.next_up]
        self.library_items = items
        titles_changed = titles != self.titles
        self.titles = titles
        if titles_changed:
            self.replace(self.library, list(items.values()))
            self.catalog_revision += 1
        if titles_changed or progress != self.progress:
            self.progress = progress
            self.library_revision += 1

    def nextUp(self) -> list[models.LibraryItem]:
        return list(self.next_up)

    async def metasFrom(self, path: str, **params) -> list[models.Meta]:
        found = await self.get(path, userId=self.user_id, Fields=ITEM_FIELDS, **params)
        items = found.get("Items", []) if isinstance(found, dict) else found
        return [self.makeMeta(item) for item in items if item.get("Type") in MEDIA_TYPES]

    async def similarTo(self, meta: models.Meta) -> list[models.Meta]:
        return await self.metasFrom(f"/Items/{server_id(meta.id)}/Similar", limit=SIMILAR_LIMIT)

    async def searchMatches(self, meta: models.Meta, name: str, year: str) -> list[dict]:
        kind = "Series" if meta.type == "series" else "Movie"
        info = {"Name": name}
        if year.isdigit():
            info["Year"] = int(year)
        query = {"SearchInfo": info, "ItemId": server_id(meta.id)}
        return await self.send_request("POST", f"/Items/RemoteSearch/{kind}", self.admin_token, json=query) or []

    async def applyMatch(self, meta: models.Meta, match: dict):
        await self.send_request("POST", f"/Items/RemoteSearch/Apply/{server_id(meta.id)}", self.admin_token,
                                params={"replaceAllImages": "true"}, json=match)
        await asyncio.sleep(SCAN_WAIT_S)
        meta.initialized = False
        await self.getMeta(meta.type, meta.id)
        await self.refresh()

    def titleFolder(self, meta: models.Meta) -> Path | None:
        path = self.paths.get(meta.id)
        if not path:
            return None
        path = Path(path)
        library_names = [name for name, kind in LIBRARIES]
        if path.is_dir() or path.parent.name in library_names:
            return path
        return path.parent

    async def removeTitle(self, meta: models.Meta):
        folder = self.titleFolder(meta)
        if folder is None:
            return
        await Gio.File.new_for_path(str(folder)).trash_async(GLib.PRIORITY_DEFAULT)
        await self.send_request("POST", "/Library/Refresh", self.admin_token)
        await asyncio.sleep(SCAN_WAIT_S)
        await self.refresh()

    def getCatalogs(self) -> list[models.Catalog]:
        catalogs = []
        for meta_type in ("movie", "series"):
            metas = self.metasOfType(meta_type)
            if not metas:
                continue
            genres = sorted({genre for meta in metas for genre in (meta.genres or [])})
            catalogs.append(models.Catalog(
                source_id="jellyfin", source_name="Jellyfin", base_url=ID_PREFIX,
                type=meta_type, id="downloaded", name=_("Downloaded"), genres=genres,
                board=True, searchable=True, pageable=True,
            ))
        return catalogs

    def metasOfType(self, meta_type: str) -> list[models.Meta]:
        items = [item for item in self.library_items.values() if item.type == meta_type]
        items.sort(key=lambda item: item.added_at, reverse=True)
        return [item.meta for item in items]

    async def getCatalog(self, catalog: models.Catalog, skip: int = 0, genre: str = "") -> list[models.Meta]:
        metas = self.metasOfType(catalog.type)
        if genre:
            metas = [meta for meta in metas if genre in (meta.genres or [])]
        return metas[skip:skip + PAGE_SIZE]

    async def search(self, catalog: models.Catalog, query: str) -> list[models.Meta]:
        words = query.lower().split()
        return [meta for meta in self.metasOfType(catalog.type)
                if all(word in searchable_text(meta) for word in words)]

    async def filterOptions(self) -> dict:
        if not self.token:
            return {}
        found = await self.get("/Items", userId=self.user_id, Recursive="true", IncludeItemTypes="Movie,Series",
                               Fields="Genres,Tags")
        options = {"Genres": set(), "Tags": set(), "OfficialRatings": set(), "Years": set()}
        for item in found.get("Items", []):
            options["Genres"].update(item.get("Genres") or [])
            options["Tags"].update(item.get("Tags") or [])
            if item.get("OfficialRating"):
                options["OfficialRatings"].add(item["OfficialRating"])
            if item.get("ProductionYear"):
                options["Years"].add(item["ProductionYear"])
        return {name: list(values) for name, values in options.items()}

    async def findItems(self, query: str, filters: dict, skip: int = 0, limit: int = PAGE_SIZE) -> list[models.Meta]:
        if not self.token:
            return []
        params = {
            "Recursive": "true",
            "IncludeItemTypes": filters["type"] or "Movie,Series",
            "SortBy": f"{filters['sort']},SortName",
            "SortOrder": "Ascending" if filters["ascending"] else "Descending",
            "StartIndex": skip,
            "Limit": limit,
        }
        if query:
            params["SearchTerm"] = query
        if filters["genres"]:
            params["Genres"] = "|".join(filters["genres"])
        if filters["tags"]:
            params["Tags"] = "|".join(filters["tags"])
        if filters["year"]:
            params["Years"] = filters["year"]
        if filters["rating"]:
            params["OfficialRatings"] = filters["rating"]
        if filters["min_score"]:
            params["MinCommunityRating"] = filters["min_score"]
        if filters["watched"]:
            params["Filters"] = filters["watched"]
        if filters["quality"] == "hd":
            params["IsHd"] = "true"
        elif filters["quality"] == "4k":
            params["Is4K"] = "true"
        if filters["subtitles"]:
            params["HasSubtitles"] = "true"
        return await self.metasFrom("/Items", **params)

    async def getMeta(self, meta_type: str, meta_id: str, force: bool = False) -> models.Meta:
        meta = self.modelFor("Meta", (meta_type, meta_id))
        if meta.initialized and not force:
            return meta
        item = await self.get(f"/Items/{server_id(meta_id)}", userId=self.user_id, Fields=ITEM_FIELDS)
        meta = self.makeMeta(item)
        if meta.type == "series":
            episodes = await self.get(f"/Shows/{server_id(meta_id)}/Episodes", userId=self.user_id,
                                      Fields="Overview,Path")
            self.fillVideos(meta, episodes.get("Items", []))
        meta.initialized = True
        return meta

    async def iterStreams(self, meta_type: str, video_id: str):
        path = self.paths.get(video_id)
        if path is None:
            item = await self.get(f"/Items/{server_id(video_id)}", userId=self.user_id, Fields="Path")
            path = item.get("Path") or ""
        if path:
            stream = models.Stream(name=_("Downloaded"), title=Path(path).name, url=path,
                                   source_id=self.source.id, source_name=self.source.name)
            yield self.source, [stream]

    def libraryItem(self, meta_id: str) -> models.LibraryItem | None:
        return self.library_items.get(meta_id)

    async def setInLibrary(self, meta: models.Meta, in_library: bool):
        pass

    async def saveProgress(self, meta: models.Meta, video_id: str, position: float, duration: float):
        watched = duration > 0 and position / duration >= WATCHED_SHARE
        now = datetime.now(timezone.utc).isoformat()
        await self.post(f"/UserItems/{server_id(video_id)}/UserData", {
            "PlaybackPositionTicks": 0 if watched else int(position * 1000) * TICKS_PER_MS,
            "Played": watched,
            "LastPlayedDate": now,
        })
        item = self.library_items.get(meta.id)
        if item is not None:
            item.update_data(
                video_id=video_id if meta.type == "series" else "",
                time_offset=0 if watched else int(position * 1000),
                duration=int(duration * 1000),
                last_watched=now,
            )
            item.meta.update_data(progress=item.progress)
            self.library_revision += 1
        video = self.getModel("Video", video_id)
        if video is not None:
            video.update_data(progress=0.0 if watched or duration <= 0 else position / duration,
                              watched=watched or video.watched)
