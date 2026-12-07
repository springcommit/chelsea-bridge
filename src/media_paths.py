import re
from pathlib import Path
from urllib.parse import quote

from gi.repository import GLib

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".webm", ".mov", ".m4v", ".ts", ".wmv", ".flv", ".mpg", ".mpeg")
LIBRARIES = (("Movies", "movies"), ("Shows", "tvshows"))
MOVIES_DIR = LIBRARIES[0][0]
SHOWS_DIR = LIBRARIES[1][0]
IMDB_TAG = re.compile(r"\s*\[imdbid-[^\]]*\]")


def is_video(path: str) -> bool:
    return path.lower().endswith(VIDEO_EXTENSIONS)


def default_folder() -> Path:
    base = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    return Path(base or Path.home() / "Downloads") / "Chelsea"


def clean_title(name: str) -> str:
    return IMDB_TAG.sub("", name or "").strip()


def library_folders(download_folder: Path) -> dict[str, Path]:
    return {name: download_folder / name for name, _kind in LIBRARIES}


def has_videos(download_folder: Path) -> bool:
    for folder in library_folders(download_folder).values():
        if folder.exists() and any(is_video(path.name) for path in folder.rglob("*")):
            return True
    return False


def safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name).strip()
    return name[:180] or "video"


def unique_path(path: Path) -> Path:
    candidate = path
    number = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        number += 1
    return candidate


def file_extension(stream) -> str:
    suffix = Path(stream.filename).suffix if stream.filename else ""
    return suffix if 2 <= len(suffix) <= 5 else ".mp4"


def title_with_year(meta) -> str:
    year = re.search(r"\d{4}", meta.release_info or meta.released or "")
    return f"{meta.name} ({year.group()})" if year else meta.name


def media_path(folder: Path, meta, video, stream) -> Path:
    title = title_with_year(meta)
    folder_name = f"{title} [imdbid-{meta.id}]" if meta.id.startswith("tt") else title
    extension = file_extension(stream)
    if video is not None and (video.season or video.episode):
        season = f"Season {video.season:02d}"
        name = f"{meta.name} S{video.season:02d}E{video.episode:02d}{extension}"
        return folder / SHOWS_DIR / safe_name(folder_name) / season / safe_name(name)
    return folder / MOVIES_DIR / safe_name(folder_name) / safe_name(title + extension)


def magnet_uri(info_hash: str, trackers: list | None = None, name: str = "") -> str:
    uri = f"magnet:?xt=urn:btih:{info_hash}"
    if name:
        uri += "&dn=" + quote(name, safe="")
    for tracker in trackers or []:
        if tracker.startswith("tracker:"):
            tracker = tracker[len("tracker:"):]
        elif tracker.startswith("dht:"):
            continue
        uri += "&tr=" + quote(tracker, safe="")
    return uri
