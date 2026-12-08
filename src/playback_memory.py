import asyncio
import json
from pathlib import Path

from gi.repository import GLib

from .integrations import models

STREAM_FIELDS = ("name", "title", "url", "info_hash", "file_index", "trackers", "filename",
                 "headers", "binge_group", "source_id", "source_name")
MAX_TITLES = 500


def _write_json_atomic(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(payload)
    temporary.replace(path)


class PlaybackMemory:

    def __init__(self):
        self.path = Path(GLib.get_user_data_dir()) / "chelsea" / "playback.json"
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            data = {}
        self.streams = data.get("streams", {})
        self.tracks = data.get("tracks", {})
        self._save_task = None
        self._save_dirty = False
        self._pending_payload = None

    def save(self, sync: bool = False):
        for remembered in (self.streams, self.tracks):
            while len(remembered) > MAX_TITLES:
                remembered.pop(next(iter(remembered)))
        payload = json.dumps({"streams": self.streams, "tracks": self.tracks})
        if sync:
            if self._save_task is not None:
                self._save_task.cancel()
                self._save_task = None
            self._save_dirty = False
            self._pending_payload = None
            _write_json_atomic(self.path, payload)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            _write_json_atomic(self.path, payload)
            return
        if loop.is_closed():
            _write_json_atomic(self.path, payload)
            return
        self._pending_payload = payload
        if self._save_task is not None and not self._save_task.done():
            self._save_dirty = True
            return
        self._save_dirty = False
        self._save_task = loop.create_task(self._flush())

    async def _flush(self):
        try:
            while True:
                payload, self._pending_payload = self._pending_payload, None
                self._save_dirty = False
                if payload is not None:
                    await asyncio.to_thread(_write_json_atomic, self.path, payload)
                if not self._save_dirty or self._pending_payload is None:
                    break
        finally:
            if self._save_task is asyncio.current_task():
                self._save_task = None

    def flush(self):
        if self._pending_payload is not None or self._save_task is not None:
            self.save(sync=True)

    def remember_stream(self, meta_id: str, video_id: str, stream: models.Stream):
        saved = {name: stream.get_property(name) for name in STREAM_FIELDS}
        saved["video_id"] = video_id
        self.streams.pop(meta_id, None)
        self.streams[meta_id] = saved
        self.save()

    def last_stream(self, meta_id: str, video_id: str) -> models.Stream | None:
        saved = self.streams.get(meta_id)
        if saved is None or saved.get("video_id") != video_id:
            return None
        stream = models.Stream()
        stream.update_data(**{name: saved[name] for name in STREAM_FIELDS if name in saved})
        return stream

    def forget_stream(self, meta_id: str):
        if self.streams.pop(meta_id, None) is not None:
            self.save()

    def remember_track(self, meta_id: str, kind: str, language: str):
        choices = self.tracks.pop(meta_id, {})
        choices[kind] = language
        self.tracks[meta_id] = choices
        self.save()

    def track(self, meta_id: str, kind: str) -> str:
        return self.tracks.get(meta_id, {}).get(kind, "")
