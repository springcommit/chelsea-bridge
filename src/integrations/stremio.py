import asyncio
import copy
import json
import time
from collections import OrderedDict
from datetime import datetime, timezone
from gettext import gettext as _
from pathlib import Path
from urllib.parse import quote

import httpx
from gi.repository import GLib

from ..core.constants import HEADERS
from ..core.http import close_client, create_async_client
from . import models
from .endpoints import (
    ADDON_CATALOG_URL,
    ADDON_COLLECTION_GET,
    ADDON_COLLECTION_SET,
    ADDON_FIELDS,
    API_URL,
    DEFAULT_ADDONS,
    GET_USER,
    LIBRARY_COLLECTION,
    LIBRARY_FIELDS,
    LIBRARY_STATE_FIELDS,
    LOGIN,
    LOGOUT,
    META_FIELDS,
    META_LIST_FIELDS,
    PROTECTED_ADDONS,
    STREAM_FIELDS,
    STREAM_HINT_FIELDS,
    VIDEO_FIELDS,
    addonBase,
    manifestUrl,
    parseDeepLink,
)
from .integration import Integration, IntegrationError, LoginFailed
from .startup_cache import StartupCache

API_TIMEOUT = 20
ADDON_TIMEOUT = 15
STREAM_TIMEOUT = 25
META_HEDGE_DELAY = 1.5
CATALOG_CACHE_TTL = 300
CATALOG_CACHE_MAX = 64
SNAPSHOT_DEBOUNCE_S = 2.0
REVALIDATE_CONCURRENCY = 2
REVALIDATE_DELAY_S = 0.75
FETCH_CONNECTIONS = 16
WATCHED_THRESHOLD = 0.9


def _library_fingerprint(raws: list | None) -> tuple:
    if not raws:
        return ()
    items = []
    for raw in raws:
        if not raw.get("_id"):
            continue
        state = raw.get("state") or {}
        items.append((
            raw.get("_id"),
            raw.get("_mtime"),
            bool(raw.get("removed")),
            bool(raw.get("temp")),
            raw.get("name"),
            raw.get("poster"),
            raw.get("posterShape"),
            state.get("lastWatched"),
            state.get("timeOffset"),
            state.get("duration"),
            state.get("video_id"),
        ))
    return tuple(items)


class ServerUnreachable(IntegrationError):
    pass


def mapped(item: dict, fields: dict) -> dict:
    return {name: item[key] for key, name in fields.items() if item.get(key) is not None}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def asText(value) -> str:
    if value is None:
        return ""
    return str(value)


def extraPath(**extra) -> str:
    parts = [f"{key}={quote(str(value), safe='')}" for key, value in extra.items() if value not in (None, "")]
    return "/" + "&".join(parts) if parts else ""


def resourceMatches(manifest: dict, resource: str, item_type: str, item_id: str) -> bool:
    for entry in manifest.get("resources") or []:
        if isinstance(entry, str):
            name, types, prefixes = entry, manifest.get("types") or [], manifest.get("idPrefixes")
        else:
            name = entry.get("name")
            types = entry.get("types") or manifest.get("types") or []
            prefixes = entry.get("idPrefixes", manifest.get("idPrefixes"))
        if name != resource or item_type not in types:
            continue
        if not prefixes or any(item_id.startswith(prefix) for prefix in prefixes):
            return True
    return False


def videoTitle(video: dict) -> str:
    return video.get("title") or video.get("name") or ""


def profileFolder(profile_id: str) -> Path:
    return Path(GLib.get_user_data_dir()) / "chelsea" / "profiles" / profile_id


class Stremio(Integration):
    __gtype_name__ = 'ChelseaIntegrationStremio'

    name = "stremio"
    display_name = "Stremio"
    supports_library = True
    supports_see_all = True
    MODEL_CLASSES = {
        'Meta': models.Meta,
        'Video': models.Video,
        'Addon': models.Addon,
        'LibraryItem': models.LibraryItem,
    }

    def __init__(self, secrets):
        super().__init__()
        self.profile = {}
        self.secrets = secrets
        self.auth_key = ""
        self.user = {}
        self.manifests = {}
        self.library_items = {}
        self.last_addons = None
        self.last_library = None
        self.catalog_cache = OrderedDict()
        self.startup_cache = StartupCache()
        self.stale_catalogs = {}
        self.snapshot_catalogs = {}
        self._snapshot_task = None
        self._snapshot_dirty = False
        self._snapshot_deadline = 0.0
        self._revalidate_limiter = asyncio.Semaphore(REVALIDATE_CONCURRENCY)
        self.http = create_async_client(
            headers=HEADERS,
            timeout=httpx.Timeout(API_TIMEOUT, pool=None),
            limits=httpx.Limits(max_connections=FETCH_CONNECTIONS),
        )

    def _profile_id(self) -> str:
        return self.profile.get("id") or "guest"

    def _cancel_snapshot_task(self):
        task = self._snapshot_task
        self._snapshot_task = None
        if task is not None and not task.done():
            task.cancel()

    def _build_snapshot(self) -> dict:
        addons = [
            [transport_url, manifest, flags]
            for transport_url, manifest, flags in (self.last_addons or [])
        ]
        library = [
            item.raw
            for item in self.library_items.values()
            if isinstance(item.raw, dict) and item.raw.get("_id")
        ]
        now_ts = time.time()
        catalogs = {
            key: {
                "saved_at": float(entry.get("saved_at") or now_ts),
                "metas": list(entry.get("metas") or ()),
            }
            for key, entry in list(self.snapshot_catalogs.items())[:StartupCache.MAX_CATALOGS]
        }
        return {
            "version": StartupCache.SCHEMA_VERSION,
            "saved_at": now_ts,
            "addons": addons,
            "library": library,
            "catalogs": catalogs,
        }

    def _schedule_snapshot_save(self):
        if not self.profile:
            return
        self._snapshot_dirty = True
        self._snapshot_deadline = time.monotonic() + SNAPSHOT_DEBOUNCE_S
        if self._snapshot_task is not None and not self._snapshot_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._snapshot_task = loop.create_task(self._flush_snapshot_save())

    async def _flush_snapshot_save(self):
        try:
            while self._snapshot_dirty:
                remaining = self._snapshot_deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    continue
                self._snapshot_dirty = False
                profile = self.profile
                if not profile:
                    break
                profile_id = self._profile_id()
                payload = self._build_snapshot()
                if not payload["addons"]:
                    continue
                await asyncio.to_thread(self.startup_cache.save, profile_id, payload)
                if self.profile is not profile:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"stremio: failed to save startup cache: {error}")
        finally:
            self._snapshot_task = None

    def _hydrate_from_snapshot(self, snapshot: dict) -> bool:
        if not isinstance(snapshot, dict) or not snapshot:
            return False
        raw_addons = snapshot.get("addons") or []
        entries = []
        addons = []
        for entry in raw_addons:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                transport_url = entry[0]
                manifest = entry[1] if isinstance(entry[1], dict) else {}
                flags = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
            elif isinstance(entry, dict):
                transport_url = entry.get("transportUrl")
                manifest = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
                flags = entry.get("flags") if isinstance(entry.get("flags"), dict) else {}
            else:
                continue
            if not isinstance(transport_url, str) or not transport_url:
                continue
            entries.append((transport_url, manifest, flags))
            if not manifest.get("id"):
                continue
            self.manifests[transport_url] = manifest
            model = self.makeAddon(transport_url, manifest, flags)
            model.installed = True
            addons.append(model)
        if not addons:
            return False

        raw_library = snapshot.get("library")
        if isinstance(raw_library, list):
            valid_raws = [raw for raw in raw_library if isinstance(raw, dict) and raw.get("_id")]
            self.last_library = _library_fingerprint(valid_raws)
            items = [self.makeLibraryItem(raw) for raw in valid_raws]
            self.library_items = {item.id: item for item in items}
            self.replace(self.library, items)
            self.library_revision += 1

        self.last_addons = entries
        self.replace(self.addons, addons)
        self.addons_revision += 1
        self.catalog_revision += 1

        raw_catalogs = snapshot.get("catalogs") or {}
        if isinstance(raw_catalogs, dict):
            now_ts = time.time()
            for catalog_key, entry in raw_catalogs.items():
                if not isinstance(catalog_key, str) or not isinstance(entry, dict):
                    continue
                metas = entry.get("metas")
                if isinstance(metas, list):
                    clean_metas = [item for item in metas if isinstance(item, dict) and item.get("id")]
                    if clean_metas:
                        self.stale_catalogs[catalog_key] = clean_metas
                        self.snapshot_catalogs[catalog_key] = {
                            "saved_at": float(entry.get("saved_at") or now_ts),
                            "metas": clean_metas[:StartupCache.MAX_CATALOG_METAS],
                        }

        if self.is_account and self.auth_key:
            self.signed_in = True
        return True

    def close(self):
        self._cancel_snapshot_task()
        if self._snapshot_dirty and self.profile:
            self._snapshot_dirty = False
            payload = self._build_snapshot()
            if payload["addons"]:
                try:
                    self.startup_cache.save(self._profile_id(), payload)
                except Exception as error:
                    print(f"stremio: failed to flush startup cache on close: {error}")
        super().close()
        close_client(self.http)


    def _protected_model_ids(self) -> set:
        return set(self.library_items.keys())

    def useProfile(self, profile: dict):
        self._cancel_snapshot_task()
        self._snapshot_dirty = False
        self.stale_catalogs.clear()
        self.snapshot_catalogs.clear()
        self.ready = False
        self.profile = profile
        self.auth_key = ""
        self.user = {}
        self.avatar_url = profile.get("avatar", "")
        self.signed_in = False
        self.library_items = {}
        self.last_addons = None
        self.last_library = None
        self.catalog_cache.clear()
        for (item_type, key), model in self.loaded_models.items():
            if item_type == 'Meta':
                model.update_data(in_library=False, progress=0.0)
        self.loaded_models.clear()
        self.replace(self.library, [])
        self.replace(self.addons, [])

    @property
    def is_account(self) -> bool:
        return bool(self.profile and self.profile.get("kind") == "stremio")

    async def start(self):
        profile_id = self._profile_id()
        profile = self.profile
        snapshot = await asyncio.to_thread(self.startup_cache.load, profile_id)
        if self.profile is not profile:
            return
        if self.is_account:
            email = self.profile["email"]
            self.auth_key = await self.secrets.load(email)
            if self.profile is not profile:
                return
            if not self.auth_key:
                self._cancel_snapshot_task()
                self._snapshot_dirty = False
                await asyncio.to_thread(self.startup_cache.clear, profile_id)
                raise LoginFailed(_("Sign in again to use this profile"))
            self.signed_in = True
            if self._hydrate_from_snapshot(snapshot):
                self.ready = True
            user_task = asyncio.create_task(self.getUser())
            refresh_task = asyncio.create_task(self.refresh())
            try:
                try:
                    await user_task
                except LoginFailed:
                    refresh_task.cancel()
                    await asyncio.gather(refresh_task, return_exceptions=True)
                    self._cancel_snapshot_task()
                    self._snapshot_dirty = False
                    self.stale_catalogs.clear()
                    self.snapshot_catalogs.clear()
                    self.ready = False
                    await asyncio.to_thread(self.startup_cache.clear, profile_id)
                    raise
                except Exception as error:
                    print(f"stremio: could not check the login, staying signed in: {error}")
                    self.signed_in = True
                await refresh_task
            except BaseException:
                for task in (user_task, refresh_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(user_task, refresh_task, return_exceptions=True)
                raise
        else:
            if self._hydrate_from_snapshot(snapshot):
                self.ready = True
            await self.refresh()
        if self.profile is not profile:
            return
        if not self.ready:
            self.ready = True
        self._schedule_snapshot_save()

    async def refresh(self):
        await asyncio.gather(self.refreshAddons(), self.refreshLibrary(), return_exceptions=True)

    async def request(self, method: str, payload: dict) -> dict | list:
        try:
            response = await self.http.post(API_URL + method, json=payload)
        except httpx.HTTPError as error:
            raise ServerUnreachable(_("Could not reach Stremio: {}").format(error)) from error
        try:
            if len(response.content) > 16384:
                data = await asyncio.to_thread(response.json)
            else:
                data = response.json()
        except ValueError as error:
            raise IntegrationError(_("Stremio sent an invalid response")) from error
        if data.get("error"):
            error = data["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            code = error.get("code") if isinstance(error, dict) else None
            if code in (1, 2, 3) or "session" in (message or "").lower():
                raise LoginFailed(message or _("Login failed"))
            raise IntegrationError(message or _("Stremio request failed"))
        return data.get("result")

    async def authed(self, method: str, payload: dict):
        if not self.auth_key:
            raise LoginFailed(_("Not signed in"))
        try:
            return await self.request(method, {"authKey": self.auth_key, **payload})
        except LoginFailed:
            await self.dropLogin()
            raise

    async def fetchJson(self, url: str, timeout: float = ADDON_TIMEOUT) -> dict:
        response = await self.http.get(url, timeout=timeout)
        response.raise_for_status()
        if len(response.content) > 16384:
            return await asyncio.to_thread(response.json)
        return response.json()


    async def getUser(self) -> dict:
        self.user = await self.authed("getUser", {"type": GET_USER}) or {}
        self.signed_in = True
        self.avatar_url = self.user.get("avatar") or self.profile.get("avatar", "")
        return self.user

    async def authenticate(self, email: str, password: str) -> tuple[str, dict]:
        result = await self.request("login", {
            "type": LOGIN,
            "email": email,
            "password": password,
            "facebook": False,
        })
        if not result or not result.get("authKey"):
            raise LoginFailed(_("The email or password is wrong."))
        return result["authKey"], result.get("user") or {}

    async def logOut(self):
        if self.auth_key:
            try:
                await self.request("logout", {"type": LOGOUT, "authKey": self.auth_key})
            except Exception as error:
                print(f"stremio: logout request failed: {error}")
        await self.dropLogin()

    async def dropLogin(self):
        profile_id = self._profile_id()
        self._cancel_snapshot_task()
        self._snapshot_dirty = False
        self.stale_catalogs.clear()
        self.snapshot_catalogs.clear()
        if self.is_account:
            self.secrets.forget(self.profile["email"])
        self.auth_key = ""
        self.user = {}
        self.signed_in = False
        await asyncio.to_thread(self.startup_cache.clear, profile_id)


    def makeMeta(self, item: dict) -> models.Meta:
        meta_type = item.get("type", "")
        model = self.modelFor('Meta', (meta_type, item["id"]))
        self.fillMeta(model, item)
        return model

    def fillMeta(self, model: models.Meta, item: dict):
        values = {name: asText(value) for name, value in mapped(item, META_FIELDS).items()}
        for key, name in META_LIST_FIELDS.items():
            if isinstance(item.get(key), list):
                values[name] = item[key]
        links = item.get("links") or []
        if not values.get("genres"):
            genres = [link.get("name") for link in links if link.get("category") == "Genres"]
            if genres:
                values["genres"] = genres
        trailers = item.get("trailerStreams") or item.get("trailers") or []
        if trailers:
            values["trailer"] = trailers[0].get("ytId") or trailers[0].get("source") or ""
        hints = item.get("behaviorHints") or {}
        if hints.get("defaultVideoId"):
            values["default_video_id"] = hints["defaultVideoId"]
        if not values.get("release_info") and item.get("year"):
            values["release_info"] = asText(item["year"])
        model.update_data(**values)
        library = self.library_items.get(model.id)
        model.update_data(
            in_library=bool(library and library.in_library),
            progress=library.progress if library else 0.0,
        )

    def fillVideos(self, model: models.Meta, videos: list):
        library = self.library_items.get(model.id)
        video_models = []
        for item in videos:
            if not item.get("id"):
                continue
            video = self.modelFor('Video', item["id"])
            values = {name: value for name, value in mapped(item, VIDEO_FIELDS).items()}
            values["title"] = videoTitle(item)
            values["overview"] = item.get("overview") or item.get("description") or ""
            values["season"] = int(values.get("season") or 0)
            values["episode"] = int(values.get("episode") or item.get("number") or 0)
            values["released"] = asText(values.get("released"))
            values["thumbnail"] = asText(values.get("thumbnail"))
            if library and library.video_id == item["id"]:
                values["progress"] = library.progress
            video.update_data(meta_id=model.id, **values)
            video_models.append(video)
        video_models.sort(key=lambda video: (video.season == 0, video.season, video.episode, video.released))
        self.replace(model.videos, video_models)

    def makeAddon(self, transport_url: str, manifest: dict, flags: dict | None = None) -> models.Addon:
        flags = flags or {}
        model = self.modelFor('Addon', transport_url)
        values = mapped(manifest, ADDON_FIELDS)
        hints = manifest.get("behaviorHints") or {}
        model.update_data(
            transport_url=transport_url,
            configurable=bool(hints.get("configurable")),
            configuration_required=bool(hints.get("configurationRequired")),
            is_official=bool(flags.get("official")),
            is_protected=bool(flags.get("protected")) or transport_url in PROTECTED_ADDONS,
            **values,
        )
        return model

    def makeStream(self, item: dict, addon: models.Addon) -> models.Stream:
        stream = models.Stream()
        values = mapped(item, STREAM_FIELDS)
        hints = item.get("behaviorHints") or {}
        values.update(mapped(hints, STREAM_HINT_FIELDS))
        proxy = hints.get("proxyHeaders") or {}
        if proxy.get("request"):
            values["headers"] = proxy["request"]
        if item.get("sources"):
            values["trackers"] = item["sources"]
        if "file_index" in values:
            values["file_index"] = int(values["file_index"])
        if not values.get("title") and values.get("description"):
            values["title"] = values["description"]
        stream.update_data(source_id=addon.id, source_name=addon.name, **values)
        return stream

    def makeLibraryItem(self, raw: dict) -> models.LibraryItem:
        model = self.modelFor('LibraryItem', raw["_id"])
        values = mapped(raw, LIBRARY_FIELDS)
        state = raw.get("state") or {}
        values.update(mapped(state, LIBRARY_STATE_FIELDS))
        for key in ("time_offset", "duration"):
            values[key] = int(values.get(key) or 0)
        for key in ("added_at", "modified_at", "last_watched", "video_id", "poster", "name", "type"):
            values[key] = asText(values.get(key))
        model.raw = raw
        model.update_data(**values)

        meta = self.modelFor('Meta', (model.type, model.id))
        if not meta.initialized:
            meta.update_data(id=model.id, type=model.type, name=model.name, poster=model.poster,
                             poster_shape=raw.get("posterShape") or "poster")
        meta.update_data(in_library=model.in_library, progress=model.progress)
        model.meta = meta
        return model


    def supporting(self, resource: str, item_type: str, item_id: str) -> list[models.Addon]:
        return [addon for addon in self.addons
                if resourceMatches(self.manifests.get(addon.transport_url, {}), resource, item_type, item_id)]

    async def loadManifest(self, transport_url: str) -> dict:
        manifest = await self.fetchJson(manifestUrl(transport_url))
        if not manifest.get("id"):
            raise IntegrationError(_("This is not a Stremio addon"))
        return manifest

    async def refreshAddons(self):
        if self.signed_in:
            try:
                result = await self.authed("addonCollectionGet", {"type": ADDON_COLLECTION_GET, "update": True})
                entries = [(item["transportUrl"], item.get("manifest") or {}, item.get("flags") or {})
                           for item in result.get("addons", [])]
            except LoginFailed:
                entries = await self.localAddonEntries()
        else:
            entries = await self.localAddonEntries()
        if entries == self.last_addons:
            return
        self.last_addons = entries
        self.catalog_cache.clear()
        self.stale_catalogs.clear()

        addons = []
        for transport_url, manifest, flags in entries:
            if not manifest.get("id"):
                continue
            self.manifests[transport_url] = manifest
            model = self.makeAddon(transport_url, manifest, flags)
            model.installed = True
            addons.append(model)
        self.replace(self.addons, addons)
        self.addons_revision += 1
        self.catalog_revision += 1
        self._schedule_snapshot_save()

    async def localAddonEntries(self) -> list:
        urls = await asyncio.to_thread(self.readLocalAddons)

        async def entry(url):
            try:
                manifest = self.manifests.get(url) or await self.loadManifest(url)
                return url, manifest, {"official": url in DEFAULT_ADDONS}
            except Exception as error:
                print(f"stremio: addon {url} failed: {error}")
                return None

        results = await asyncio.gather(*(entry(url) for url in urls))
        return [result for result in results if result]

    async def saveAddons(self, addons: list[models.Addon]):
        if self.signed_in:
            payload = [{
                "transportUrl": addon.transport_url,
                "transportName": "http",
                "manifest": self.manifests[addon.transport_url],
                "flags": {"official": addon.is_official, "protected": addon.is_protected},
            } for addon in addons]
            await self.authed("addonCollectionSet", {"type": ADDON_COLLECTION_SET, "addons": payload})
        else:
            await asyncio.to_thread(self.writeLocalAddons, [addon.transport_url for addon in addons])
        for addon in self.addons:
            addon.installed = False
        for addon in addons:
            addon.installed = True
        self.last_addons = [
            (addon.transport_url, self.manifests[addon.transport_url],
             {"official": addon.is_official, "protected": addon.is_protected})
            for addon in addons
            if addon.transport_url in self.manifests
        ]
        self.replace(self.addons, addons)
        self.catalog_cache.clear()
        self.stale_catalogs.clear()
        self.addons_revision += 1
        self.catalog_revision += 1
        self._schedule_snapshot_save()

    async def installAddon(self, transport_url: str) -> models.Addon:
        transport_url = manifestUrl(transport_url)
        manifest = await self.loadManifest(transport_url)
        self.manifests[transport_url] = manifest
        addon = self.makeAddon(transport_url, manifest)
        addons = [item for item in self.addons if item.transport_url != transport_url and item.id != addon.id]
        addons.append(addon)
        await self.saveAddons(addons)
        return addon

    def parseLink(self, uri: str) -> dict | None:
        return parseDeepLink(uri)

    def owns_meta(self, meta_id: str) -> bool:
        return True

    def owns_catalog(self, catalog: models.Catalog) -> bool:
        return catalog.source_id != "jellyfin"

    def configureUrl(self, addon: models.Addon) -> str:
        return addonBase(addon.transport_url) + "/configure"

    async def previewAddon(self, transport_url: str) -> models.Addon:
        transport_url = manifestUrl(transport_url)
        manifest = await self.loadManifest(transport_url)
        self.manifests[transport_url] = manifest
        addon = self.makeAddon(transport_url, manifest)
        addon.installed = any(item.transport_url == transport_url for item in self.addons)
        return addon

    async def removeAddon(self, addon: models.Addon):
        if addon.is_protected:
            raise IntegrationError(_("This addon can't be removed"))
        await self.saveAddons([item for item in self.addons if item is not addon])

    async def getAddonCatalog(self) -> list[models.Addon]:
        result = await self.fetchJson(ADDON_CATALOG_URL)
        addons = []
        for item in result:
            transport_url = item.get("transportUrl")
            manifest = item.get("manifest") or {}
            if not transport_url or not manifest.get("id"):
                continue
            self.manifests.setdefault(transport_url, manifest)
            addon = self.makeAddon(transport_url, manifest, item.get("flags"))
            addon.installed = any(installed.transport_url == transport_url for installed in self.addons)
            addons.append(addon)
        return addons


    def getCatalogs(self) -> list[models.Catalog]:
        catalogs = []
        for addon in self.addons:
            base = addonBase(addon.transport_url)
            for item in addon.catalogs or []:
                extra = item.get("extra") or []
                names = {entry.get("name") for entry in extra}
                required = {entry.get("name") for entry in extra if entry.get("isRequired")}
                required.update(item.get("extraRequired") or [])
                names.update(item.get("extraSupported") or [])
                genres = []
                for entry in extra:
                    if entry.get("name") == "genre":
                        genres = entry.get("options") or []
                catalogs.append(models.Catalog(
                    source_id=addon.id,
                    source_name=addon.name,
                    base_url=base,
                    type=item.get("type", ""),
                    id=item.get("id", ""),
                    name=item.get("name") or "",
                    genres=genres,
                    genre_required="genre" in required,
                    board=not required,
                    searchable="search" in names,
                    pageable="skip" in names,
                ))
        return catalogs

    def _store_catalog_cache(self, key, metas: list[models.Meta]):
        self.catalog_cache[key] = (time.monotonic(), metas)
        self.catalog_cache.move_to_end(key)
        while len(self.catalog_cache) > CATALOG_CACHE_MAX:
            self.catalog_cache.popitem(last=False)

    @staticmethod
    def _catalog_signature(metas: list[models.Meta]) -> list[tuple]:
        return [
            (meta.id, meta.name, meta.poster, meta.background, meta.logo, meta.description)
            for meta in metas[:StartupCache.MAX_CATALOG_METAS]
        ]

    async def _revalidate_catalog(self, catalog: models.Catalog, previous_signature: list[tuple]):
        profile = self.profile
        try:
            await asyncio.sleep(REVALIDATE_DELAY_S)
            if self.profile is not profile:
                return
            async with self._revalidate_limiter:
                if self.profile is not profile:
                    return
                metas = await self.fetchCatalog(catalog)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"stremio: background revalidation for {catalog.key} failed: {error}")
            return
        if self.profile is not profile:
            return
        self._store_catalog_cache(('catalog', catalog.key, 0, ""), metas)
        if self._catalog_signature(metas) != previous_signature:
            self.emit("catalog-updated", catalog.key)

    async def fetchCatalog(self, catalog: models.Catalog, **extra) -> list[models.Meta]:
        profile = self.profile
        url = f"{catalog.base_url}/catalog/{catalog.type}/{quote(catalog.id, safe='')}{extraPath(**extra)}.json"
        result = await self.fetchJson(url)
        raw_items = [item for item in (result.get("metas") or []) if isinstance(item, dict) and item.get("id")]
        metas = []
        for item in raw_items:
            item.setdefault("type", catalog.type)
            metas.append(self.makeMeta(item))
        if (
            self.profile is profile
            and not extra.get("skip")
            and not extra.get("genre")
            and not extra.get("search")
        ):
            self.snapshot_catalogs[catalog.key] = {
                "saved_at": time.time(),
                "metas": [
                    StartupCache.trim_catalog_meta(item, catalog.type)
                    for item in raw_items[:StartupCache.MAX_CATALOG_METAS]
                ],
            }
            self._schedule_snapshot_save()
        return metas

    async def getCatalog(self, catalog: models.Catalog, skip: int = 0, genre: str = "") -> list[models.Meta]:
        if catalog.genre_required and not genre and catalog.genres:
            genre = catalog.genres[0]
        key = ('catalog', catalog.key, skip, genre)
        cached = self.catalog_cache.get(key)
        if cached is not None:
            fetched_at, metas = cached
            if time.monotonic() - fetched_at < CATALOG_CACHE_TTL:
                self.catalog_cache.move_to_end(key)
                return list(metas)
            self.catalog_cache.pop(key, None)

        if skip == 0 and not genre and catalog.key in self.stale_catalogs:
            raw_metas = self.stale_catalogs.pop(catalog.key)
            metas = [
                self.makeMeta(dict(item, type=item.get("type") or catalog.type))
                for item in raw_metas
                if isinstance(item, dict) and item.get("id")
            ]
            self._store_catalog_cache(key, metas)
            self.runInBackground(self._revalidate_catalog(catalog, self._catalog_signature(metas)))
            return list(metas)

        async def fetch():
            metas = await self.fetchCatalog(catalog, genre=genre, skip=skip or None)
            self._store_catalog_cache(key, metas)
            return list(metas)

        return await self.shared(key, fetch)

    async def search(self, catalog: models.Catalog, query: str) -> list[models.Meta]:
        return await self.shared(('search', catalog.key, query),
                                 lambda: self.fetchCatalog(catalog, search=query))

    async def getMeta(self, meta_type: str, meta_id: str, force: bool = False) -> models.Meta:
        model = self.modelFor('Meta', (meta_type, meta_id))
        if model.initialized and not force:
            return model
        return await self.shared(('meta', meta_type, meta_id), lambda: self.fetchMeta(meta_type, meta_id))

    async def fetchMeta(self, meta_type: str, meta_id: str) -> models.Meta:
        model = self.modelFor('Meta', (meta_type, meta_id))
        addons = self.supporting("meta", meta_type, meta_id)
        if not addons:
            if model.name:
                model.initialized = True
                return model
            raise IntegrationError(_("No addon could load this title"))

        errors = []

        async def fetch_from(addon):
            url = f"{addonBase(addon.transport_url)}/meta/{meta_type}/{quote(meta_id, safe='')}.json"
            try:
                result = await self.fetchJson(url)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                errors.append(f"{addon.name}: {error}")
                return None
            return result.get("meta") or None

        primary = asyncio.create_task(fetch_from(addons[0]))
        pending = {primary}
        item = None
        try:
            done, pending = await asyncio.wait(
                pending,
                timeout=META_HEDGE_DELAY if len(addons) > 1 else None,
            )
            if primary in done:
                item = primary.result()
            if item is None and len(addons) > 1:
                for addon in addons[1:]:
                    pending.add(asyncio.create_task(fetch_from(addon)))
                while pending and item is None:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    ordered = ([primary] if primary in done else []) + [
                        task for task in done if task is not primary
                    ]
                    for task in ordered:
                        candidate = task.result()
                        if candidate is not None:
                            item = candidate
                            break
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        if item is not None:
            item.setdefault("id", meta_id)
            item.setdefault("type", meta_type)
            self.fillMeta(model, item)
            self.fillVideos(model, item.get("videos") or [])
            model.initialized = True
            return model
        if model.name:
            model.initialized = True
            return model
        raise IntegrationError(_("No addon could load this title") + (": " + "; ".join(errors) if errors else ""))

    async def iterStreams(self, meta_type: str, video_id: str):
        addons = self.supporting("stream", meta_type, video_id)

        async def fetch(addon):
            url = f"{addonBase(addon.transport_url)}/stream/{meta_type}/{quote(video_id, safe='')}.json"
            try:
                result = await self.fetchJson(url, timeout=STREAM_TIMEOUT)
            except Exception as error:
                print(f"stremio: streams from {addon.name} failed: {error}")
                return addon, []
            return addon, [self.makeStream(item, addon) for item in result.get("streams") or []]

        for future in asyncio.as_completed([fetch(addon) for addon in addons]):
            addon, streams = await future
            yield addon, streams

    async def getSubtitles(self, meta_type: str, video_id: str, **extra) -> list[models.Subtitle]:
        addons = self.supporting("subtitles", meta_type, video_id)

        async def fetch(addon):
            url = (f"{addonBase(addon.transport_url)}/subtitles/{meta_type}/"
                   f"{quote(video_id, safe='')}{extraPath(**extra)}.json")
            try:
                result = await self.fetchJson(url)
            except Exception as error:
                print(f"stremio: subtitles from {addon.name} failed: {error}")
                return []
            return [models.Subtitle(id=asText(item.get("id")), url=item["url"], lang=item.get("lang") or "",
                                    source_name=addon.name)
                    for item in result.get("subtitles") or [] if item.get("url")]

        results = await asyncio.gather(*(fetch(addon) for addon in addons))
        return [subtitle for result in results for subtitle in result]


    async def refreshLibrary(self):
        if self.signed_in:
            raws = await self.authed("datastoreGet", {"collection": LIBRARY_COLLECTION, "ids": [], "all": True})
        else:
            raws = await asyncio.to_thread(self.readLocalLibrary)
        fingerprint = _library_fingerprint(raws)
        if fingerprint == self.last_library:
            return
        self.last_library = fingerprint
        items = [self.makeLibraryItem(raw) for raw in raws or [] if raw.get("_id")]
        self.library_items = {item.id: item for item in items}
        self.replace(self.library, items)
        self.library_revision += 1
        self._schedule_snapshot_save()

    def localPath(self, name: str) -> Path:
        return profileFolder(self.profile.get("id", "guest")) / name

    def readLocalAddons(self) -> list:
        try:
            urls = json.loads(self.localPath("addons.json").read_text())
        except FileNotFoundError:
            return list(DEFAULT_ADDONS)
        except Exception as error:
            print(f"stremio: local addons are unreadable: {error}")
            return list(DEFAULT_ADDONS)
        return urls or list(DEFAULT_ADDONS)

    def writeLocalAddons(self, urls: list):
        self.writeJson("addons.json", urls)

    def writeJson(self, name: str, value):
        path = self.localPath(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value))
        temporary.replace(path)

    def readLocalLibrary(self) -> list:
        path = self.localPath("library.json")
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return []
        except Exception as error:
            print(f"stremio: local library is unreadable: {error}")
            return []

    def writeLocalLibrary(self, raws: list):
        self.writeJson("library.json", raws)

    async def putLibraryItem(self, raw: dict):
        raw["_mtime"] = now()
        item = self.makeLibraryItem(raw)
        if item.id not in self.library_items:
            self.library_items[item.id] = item
            self.library.append(item)
        self.library_revision += 1
        if self.signed_in:
            await self.authed("datastorePut", {"collection": LIBRARY_COLLECTION, "changes": [raw]})
        else:
            raws = [entry.raw for entry in self.library_items.values()]
            await asyncio.to_thread(self.writeLocalLibrary, raws)
        self._schedule_snapshot_save()

    def libraryItem(self, meta_id: str) -> models.LibraryItem | None:
        return self.library_items.get(meta_id)

    def libraryRaw(self, meta: models.Meta) -> dict:
        existing = self.library_items.get(meta.id)
        if existing is not None:
            raw = copy.deepcopy(existing.raw)
        else:
            raw = {
                "_id": meta.id,
                "_ctime": now(),
                "removed": True,
                "temp": True,
                "state": {
                    "lastWatched": None,
                    "timeWatched": 0,
                    "timeOffset": 0,
                    "overallTimeWatched": 0,
                    "timesWatched": 0,
                    "flaggedWatched": 0,
                    "duration": 0,
                    "video_id": None,
                    "watched": None,
                    "noNotif": False,
                },
                "behaviorHints": {"defaultVideoId": meta.default_video_id or None},
            }
        raw.update({
            "name": meta.name,
            "type": meta.type,
            "poster": meta.poster or None,
            "posterShape": meta.poster_shape or "poster",
        })
        return raw

    async def setInLibrary(self, meta: models.Meta, in_library: bool):
        raw = self.libraryRaw(meta)
        raw["removed"] = not in_library
        raw["temp"] = False
        await self.putLibraryItem(raw)

    async def saveProgress(self, meta: models.Meta, video_id: str, position: float, duration: float):
        if duration <= 0:
            return
        raw = self.libraryRaw(meta)
        state = raw.setdefault("state", {})
        previous_offset = int(state.get("timeOffset") or 0)
        position_ms = int(position * 1000)
        duration_ms = int(duration * 1000)
        finished = position / duration >= WATCHED_THRESHOLD

        state["lastWatched"] = now()
        state["duration"] = duration_ms
        state["video_id"] = video_id
        state["timeWatched"] = int(state.get("timeWatched") or 0) + max(0, position_ms - previous_offset)
        state["overallTimeWatched"] = int(state.get("overallTimeWatched") or 0) + max(0, position_ms - previous_offset)
        if finished:
            state["timeOffset"] = 0
            state["timesWatched"] = int(state.get("timesWatched") or 0) + 1
            state["flaggedWatched"] = 1
        else:
            state["timeOffset"] = position_ms
        if raw.get("removed") and not raw.get("temp"):
            raw["temp"] = True
        await self.putLibraryItem(raw)

        video = self.getModel('Video', video_id)
        if video is not None:
            video.update_data(progress=0.0 if finished else position / duration, watched=finished or video.watched)

    async def removeFromWatched(self, meta: models.Meta):
        existing = self.library_items.get(meta.id)
        if existing is None:
            meta.update_data(progress=0.0)
            return
        previous_video_id = existing.video_id
        raw = self.libraryRaw(meta)
        if raw.get("removed"):
            raw["temp"] = False
        state = raw.setdefault("state", {})
        state["lastWatched"] = None
        state["timeOffset"] = 0
        state["duration"] = 0
        state["video_id"] = None
        state["flaggedWatched"] = 0
        state["timesWatched"] = 0
        state["watched"] = None
        if previous_video_id:
            video = self.getModel('Video', previous_video_id)
            if video is not None:
                video.update_data(progress=0.0, watched=False)
        for video in meta.videos:
            video.update_data(progress=0.0, watched=False)
        await self.putLibraryItem(raw)
