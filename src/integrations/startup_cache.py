import json
import re
import time
from pathlib import Path

from gi.repository import GLib

SCHEMA_VERSION = 1
MAX_CATALOGS = 12
MAX_CATALOG_METAS = 25
CATALOG_TTL_S = 7 * 24 * 60 * 60

_SAFE_PROFILE_RE = re.compile(r"[^A-Za-z0-9_-]+")

_CATALOG_META_KEYS = (
    "id",
    "type",
    "name",
    "poster",
    "posterShape",
    "background",
    "logo",
    "description",
    "releaseInfo",
    "released",
    "runtime",
    "imdbRating",
    "genres",
    "cast",
    "director",
    "year",
)


def _sanitize_profile_id(profile_id: str | None) -> str:
    cleaned = _SAFE_PROFILE_RE.sub("_", str(profile_id or "").strip()).strip("_")
    return cleaned or "guest"


def trim_catalog_meta(item: dict, default_type: str = "") -> dict:
    trimmed = {key: item[key] for key in _CATALOG_META_KEYS if item.get(key) is not None}
    if default_type and not trimmed.get("type"):
        trimmed["type"] = default_type
    if not trimmed.get("genres"):
        links = item.get("links")
        if isinstance(links, list):
            genres = [
                link.get("name")
                for link in links
                if isinstance(link, dict) and link.get("category") == "Genres" and link.get("name")
            ]
            if genres:
                trimmed["genres"] = genres
    trailers = item.get("trailerStreams") or item.get("trailers")
    if isinstance(trailers, list) and trailers and isinstance(trailers[0], dict):
        source = trailers[0].get("ytId") or trailers[0].get("source")
        if source:
            trimmed["trailers"] = [{"source": source}]
    hints = item.get("behaviorHints")
    if isinstance(hints, dict) and hints.get("defaultVideoId"):
        trimmed["behaviorHints"] = {"defaultVideoId": hints["defaultVideoId"]}
    return trimmed


class StartupCache:
    SCHEMA_VERSION = SCHEMA_VERSION
    MAX_CATALOGS = MAX_CATALOGS
    MAX_CATALOG_METAS = MAX_CATALOG_METAS
    CATALOG_TTL_S = CATALOG_TTL_S
    trim_catalog_meta = staticmethod(trim_catalog_meta)

    def __init__(self, root: Path | None = None):
        self._root = Path(root) if root is not None else None

    @property
    def root(self) -> Path:
        if self._root is not None:
            return self._root
        return Path(GLib.get_user_cache_dir()) / "chelsea" / "startup"

    def path(self, profile_id: str | None) -> Path:
        return self.root / f"{_sanitize_profile_id(profile_id)}.json"

    def load(self, profile_id: str | None) -> dict:
        target = self.path(profile_id)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return {}
        if not isinstance(data, dict) or data.get("version") != self.SCHEMA_VERSION:
            return {}

        now = time.time()
        root_saved_at = data.get("saved_at")
        if root_saved_at is not None:
            if not isinstance(root_saved_at, (int, float)) or now - root_saved_at > self.CATALOG_TTL_S:
                return {}

        addons = data.get("addons")
        library = data.get("library")
        raw_catalogs = data.get("catalogs")
        if addons is None:
            addons = []
        if library is None:
            library = []
        if raw_catalogs is None:
            raw_catalogs = {}
        if not isinstance(addons, list) or not isinstance(library, list) or not isinstance(raw_catalogs, dict):
            return {}

        catalogs = {}
        for key, entry in raw_catalogs.items():
            if len(catalogs) >= self.MAX_CATALOGS:
                break
            if not isinstance(key, str) or not isinstance(entry, dict):
                continue
            saved_at = entry.get("saved_at")
            metas = entry.get("metas")
            if not isinstance(saved_at, (int, float)) or now - saved_at > self.CATALOG_TTL_S:
                continue
            if not isinstance(metas, list):
                continue
            catalogs[key] = {
                "saved_at": float(saved_at),
                "metas": [
                    trim_catalog_meta(item)
                    for item in metas[:self.MAX_CATALOG_METAS]
                    if isinstance(item, dict) and item.get("id")
                ],
            }

        return {
            "addons": addons,
            "library": library,
            "catalogs": catalogs,
        }

    def save(self, profile_id: str | None, snapshot: dict) -> None:
        if not isinstance(snapshot, dict):
            return
        target = self.path(profile_id)
        target.parent.mkdir(parents=True, exist_ok=True)

        now = time.time()
        addons = list(snapshot.get("addons") or [])
        library = list(snapshot.get("library") or [])
        raw_catalogs = snapshot.get("catalogs") or {}

        trimmed_catalogs = {}
        if isinstance(raw_catalogs, dict):
            for key, entry in raw_catalogs.items():
                if len(trimmed_catalogs) >= self.MAX_CATALOGS:
                    break
                if not isinstance(key, str) or not isinstance(entry, dict):
                    continue
                metas = entry.get("metas")
                if not isinstance(metas, list):
                    continue
                saved_at = entry.get("saved_at")
                if not isinstance(saved_at, (int, float)):
                    saved_at = now
                trimmed_catalogs[key] = {
                    "saved_at": float(saved_at),
                    "metas": [
                        trim_catalog_meta(item)
                        for item in metas[:self.MAX_CATALOG_METAS]
                        if isinstance(item, dict) and item.get("id")
                    ],
                }

        payload = {
            "version": self.SCHEMA_VERSION,
            "saved_at": float(snapshot.get("saved_at") if isinstance(snapshot.get("saved_at"), (int, float)) else now),
            "addons": addons,
            "library": library,
            "catalogs": trimmed_catalogs,
        }

        temporary = target.with_suffix(".tmp")
        try:
            temporary.unlink(missing_ok=True)
            temporary.touch(mode=0o600)
            temporary.chmod(0o600)
            temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            temporary.replace(target)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def clear(self, profile_id: str | None) -> None:
        target = self.path(profile_id)
        target.unlink(missing_ok=True)
        target.with_suffix(".tmp").unlink(missing_ok=True)
