import asyncio
import json
import os
import time
import uuid
from pathlib import Path

import httpx
from gi.repository import Gio, GLib, GObject

from .core.constants import HEADERS
from .core.http import close_client, create_async_client
from .integrations import models
from .core.media_paths import default_folder, media_path, unique_path

CHUNK_SIZE = 256 * 1024
WRITE_BUFFER_SIZE = 1024 * 1024
UPDATE_INTERVAL_S = 0.5
MAX_RUNNING = 2
SAVED_FIELDS = ("id", "title", "subtitle", "poster", "meta_id", "meta_type", "video_id",
                "path", "url", "info_hash", "file_index", "trackers", "headers",
                "state", "size", "downloaded")


def _write_json_atomic(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(payload)
    temporary.replace(path)


class Downloads(GObject.Object):
    __gtype_name__ = "ChelseaDownloads"

    active = GObject.Property(type=int, default=0)

    __gsignals__ = {
        "finished": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(self, settings, engine, start_engine):
        super().__init__()
        self.settings = settings
        self.engine = engine
        self.start_engine = start_engine
        self.store = Gio.ListStore(item_type=models.Download)
        self.finished = Gio.ListStore(item_type=models.Download)
        self.tasks = {}
        self._save_task = None
        self._save_dirty = False
        self._pending_payload = None
        self.http = create_async_client(background=False, headers=HEADERS, timeout=httpx.Timeout(30, read=None))
        self.load_history()

    def history_path(self) -> Path:
        return Path(GLib.get_user_data_dir()) / "chelsea" / "downloads.json"

    def load_history(self):
        try:
            entries = json.loads(self.history_path().read_text())
        except (FileNotFoundError, ValueError):
            return
        has_finished = False
        for entry in entries:
            item = models.Download()
            item.update_data(**{key: value for key, value in entry.items() if key in SAVED_FIELDS})
            if not item.title:
                item.title = Path(item.path).stem
            if item.state == "done":
                item.progress = 1.0
                self.finished.append(item)
                has_finished = True
                continue
            if item.state in ("downloading", "queued"):
                item.state = "paused"
            if item.size:
                item.progress = item.downloaded / item.size
            self.store.append(item)
        if has_finished:
            GLib.idle_add(self._schedule_prune_missing)

    def _schedule_prune_missing(self):
        if self.finished.get_n_items() > 0:
            asyncio.create_task(self._prune_missing_finished())
        return GLib.SOURCE_REMOVE

    async def _prune_missing_finished(self):
        paths = [item.path for item in self.finished]
        missing = await asyncio.to_thread(lambda: {path for path in paths if not Path(path).exists()})
        if not missing:
            return
        changed = False
        for item in list(self.finished):
            if item.path in missing:
                found, position = self.finished.find(item)
                if found:
                    self.finished.remove(position)
                    changed = True
        if changed:
            self.save_history()

    def save_history(self, sync: bool = False):
        items = list(self.store) + list(self.finished)
        entries = [{key: item.get_property(key) for key in SAVED_FIELDS} for item in items]
        payload = json.dumps(entries)
        path = self.history_path()
        if sync:
            if self._save_task is not None:
                self._save_task.cancel()
                self._save_task = None
            self._save_dirty = False
            self._pending_payload = None
            _write_json_atomic(path, payload)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            _write_json_atomic(path, payload)
            return
        if loop.is_closed():
            _write_json_atomic(path, payload)
            return
        self._pending_payload = payload
        if self._save_task is not None and not self._save_task.done():
            self._save_dirty = True
            return
        self._save_dirty = False
        self._save_task = loop.create_task(self._flush_history(path))

    async def _flush_history(self, path: Path):
        try:
            while True:
                payload, self._pending_payload = self._pending_payload, None
                self._save_dirty = False
                if payload is not None:
                    await asyncio.to_thread(_write_json_atomic, path, payload)
                if not self._save_dirty or self._pending_payload is None:
                    break
        finally:
            if self._save_task is asyncio.current_task():
                self._save_task = None

    def update_active(self):
        self.active = sum(1 for item in self.store if item.state in ("downloading", "queued"))

    def folder(self) -> Path:
        chosen = self.settings.get_string("download-folder")
        return Path(chosen) if chosen else default_folder()

    def add(self, meta, video, stream, subtitle: str) -> models.Download:
        path = unique_path(media_path(self.folder(), meta, video, stream))
        path.parent.mkdir(parents=True, exist_ok=True)
        item = models.Download()
        item.update_data(
            id=uuid.uuid4().hex, title=meta.name, subtitle=subtitle, poster=meta.poster,
            meta_id=meta.id, meta_type=meta.type, video_id=video.id if video is not None else meta.id,
            path=str(path), url=stream.url, info_hash=stream.info_hash, file_index=stream.file_index,
            trackers=stream.trackers or [], headers=stream.headers or {},
        )
        self.store.insert(0, item)
        self.start(item)
        return item

    def start(self, item: models.Download):
        item.state = "queued"
        self.start_next()

    def start_next(self):
        running = sum(1 for item in self.store if item.state == "downloading")
        for item in reversed(list(self.store)):
            if running >= MAX_RUNNING:
                break
            if item.state == "queued":
                item.state = "downloading"
                self.tasks[item.id] = asyncio.create_task(self.run(item))
                running += 1
        self.update_active()
        self.save_history()

    def pause(self, item: models.Download):
        task = self.tasks.pop(item.id, None)
        if task:
            task.cancel()
        item.update_data(state="paused", speed=0.0)
        self.start_next()

    def remove(self, item: models.Download, delete_file: bool):
        task = self.tasks.pop(item.id, None)
        if task:
            task.cancel()
        if delete_file:
            try:
                os.remove(item.path)
            except FileNotFoundError:
                pass
        for store in (self.store, self.finished):
            found, position = store.find(item)
            if found:
                store.remove(position)
        self.start_next()

    def forget_missing(self):
        for item in list(self.finished):
            if not Path(item.path).exists():
                found, position = self.finished.find(item)
                if found:
                    self.finished.remove(position)
        self.save_history()

    def close(self):
        for task in self.tasks.values():
            task.cancel()
        close_client(self.http)
        self.save_history(sync=True)

    async def source_url(self, item: models.Download) -> str:
        if not item.info_hash:
            return item.url
        if not self.start_engine():
            raise RuntimeError(self.engine.error)
        file_index = item.file_index if item.file_index >= 0 else None
        info = await self.engine.stream(item.info_hash, file_index, item.trackers)
        self.match_extension(item, info)
        return info["url"]

    def match_extension(self, item: models.Download, info: dict):
        path = Path(item.path)
        if path.exists():
            return
        for torrent_file in self.engine.getFiles(info["torrent_id"]):
            if torrent_file.index == info["file_index"]:
                suffix = Path(torrent_file.path).suffix
                if suffix and suffix != path.suffix:
                    item.path = str(unique_path(path.with_suffix(suffix)))
                return

    async def run(self, item: models.Download):
        try:
            url = await self.source_url(item)
            await self.fetch(item, url)
            item.update_data(state="done", progress=1.0, speed=0.0)
            found, position = self.store.find(item)
            if found:
                self.store.remove(position)
            self.finished.insert(0, item)
            self.emit("finished", item)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"download {item.path}: {error}")
            item.update_data(state="failed", speed=0.0)
        finally:
            if self.tasks.get(item.id) is asyncio.current_task():
                self.tasks.pop(item.id)
                self.start_next()

    async def fetch(self, item: models.Download, url: str):
        path = Path(item.path)
        offset = path.stat().st_size if path.exists() else 0
        headers = dict(item.headers or {})
        if offset:
            headers["Range"] = f"bytes={offset}-"
        async with self.http.stream("GET", url, headers=headers) as response:
            if response.status_code == 416:
                return
            response.raise_for_status()
            if offset and response.status_code != 206:
                offset = 0
            length = int(response.headers.get("Content-Length") or 0)
            if length:
                item.size = offset + length
            done = offset
            shown = done
            shown_at = time.monotonic()
            with open(path, "ab" if offset else "wb") as output:
                buffer = bytearray()
                try:
                    async for chunk in response.aiter_bytes(CHUNK_SIZE):
                        buffer.extend(chunk)
                        done += len(chunk)
                        if len(buffer) >= WRITE_BUFFER_SIZE:
                            data = bytes(buffer)
                            buffer.clear()
                            await asyncio.to_thread(output.write, data)
                        now = time.monotonic()
                        if now - shown_at >= UPDATE_INTERVAL_S:
                            speed = (done - shown) / (now - shown_at)
                            shown, shown_at = done, now
                            progress = done / item.size if item.size else 0.0
                            item.update_data(downloaded=done, progress=progress, speed=speed)
                    if buffer:
                        data = bytes(buffer)
                        buffer.clear()
                        await asyncio.to_thread(output.write, data)
                except BaseException:
                    if buffer:
                        output.write(buffer)
                        buffer.clear()
                    raise
            item.downloaded = done
