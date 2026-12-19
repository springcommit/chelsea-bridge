import asyncio
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi
import httpx
from diskcache import Cache

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, GObject

from ..core.async_utils import shared_task
from ..core.constants import HEADERS
from ..core.http import close_client, create_async_client

FETCH_CONNECTIONS = 8
IMAGE_TIMEOUT = 15
IMAGE_RETRIES = 1
IMAGE_TTL = 30 * 24 * 60 * 60
CACHE_SIZE_LIMIT = 500 * 1024 * 1024
TEXTURE_CACHE_BYTES = 128 * 1024 * 1024
APPLY_BATCH_SIZE = 2
APPLY_INTERVAL_MS = 16
FAILED_URL_LIMIT = 1000


class Images:

    def __init__(self, cache_name: str = "chelsea"):
        self.http = create_async_client(
            headers=HEADERS,
            retries=IMAGE_RETRIES,
            timeout=httpx.Timeout(IMAGE_TIMEOUT, pool=None),
            limits=httpx.Limits(max_connections=FETCH_CONNECTIONS),
        )
        self.priority_http = create_async_client(
            headers=HEADERS,
            timeout=httpx.Timeout(IMAGE_TIMEOUT, pool=None),
            limits=httpx.Limits(max_connections=4),
        )
        cache_folder = Path(GLib.get_user_cache_dir()) / cache_name / "images"
        self.cache = Cache(
            str(cache_folder),
            size_limit=CACHE_SIZE_LIMIT,
            eviction_policy="least-recently-used",
        )
        worker_count = max(2, min(4, os.cpu_count() or 2))
        self.decoder = ThreadPoolExecutor(max_workers=worker_count)
        self.pending = {}
        self.textures = OrderedDict()
        self.texture_bytes = 0
        self.users = {}
        self._failed_urls = set()
        self._apply_queue = OrderedDict()
        self._apply_source = 0
        self._apply_budget = APPLY_BATCH_SIZE
        self._scroll_paused = False
        self._closed = False

    def close(self):
        self._closed = True
        self._scroll_paused = False
        if self._apply_source:
            GLib.source_remove(self._apply_source)
            self._apply_source = 0
        self._apply_queue.clear()
        self._failed_urls.clear()
        close_client(self.http)
        close_client(self.priority_http)
        self.decoder.shutdown(wait=False, cancel_futures=True)
        self.cache.close()

    def set_scroll_paused(self, paused: bool):
        if self._scroll_paused == paused:
            return
        self._scroll_paused = paused
        if paused:
            if self._apply_source:
                GLib.source_remove(self._apply_source)
                self._apply_source = 0
        elif self._apply_queue and not self._apply_source and not self._closed:
            self._apply_budget = APPLY_BATCH_SIZE
            self._apply_source = GLib.timeout_add(
                APPLY_INTERVAL_MS,
                self._flush_apply_queue,
                priority=GLib.PRIORITY_DEFAULT_IDLE,
            )

    def shared(self, key, factory):
        return shared_task(self.pending, key, factory)

    async def _fetch_bytes(self, url: str, priority: bool = False) -> bytes:
        client = self.priority_http if priority else self.http
        response = await client.get(url)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            if 400 <= error.response.status_code < 500:
                if len(self._failed_urls) >= FAILED_URL_LIMIT:
                    self._failed_urls.clear()
                self._failed_urls.add(url)
            raise
        return response.content

    def _try_cache_decode(self, url: str, max_width: int, max_height: int):
        if self._closed:
            return None
        try:
            raw = self.cache.get(url)
        except Exception:
            return None
        if raw is None:
            return None
        return self.decode(raw, max_width, max_height)

    def _decode_and_store(self, url: str, raw: bytes, max_width: int, max_height: int):
        result = self.decode(raw, max_width, max_height)
        if not self._closed:
            try:
                self.cache.set(url, raw, expire=IMAGE_TTL)
            except Exception:
                if not self._closed:
                    raise
        return result

    @staticmethod
    def decode(raw: bytes, max_width: int = 0, max_height: int = 0) -> tuple[Gdk.Paintable, int]:
        if max_width > 0 or max_height > 0:
            loader = GdkPixbuf.PixbufLoader()

            def on_size_prepared(ldr, w, h):
                if w <= 0 or h <= 0:
                    return
                scale = 1.0
                if max_width > 0 and w > max_width:
                    scale = min(scale, max_width / w)
                if max_height > 0 and h > max_height:
                    scale = min(scale, max_height / h)
                if scale < 1.0:
                    ldr.set_size(max(1, round(w * scale)), max(1, round(h * scale)))

            loader.connect("size-prepared", on_size_prepared)
            closed = False
            try:
                loader.write(raw)
                loader.close()
                closed = True
                pixbuf = loader.get_pixbuf()
                if pixbuf is not None:
                    pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
                    if not pixbuf.get_has_alpha():
                        pixbuf = pixbuf.add_alpha(False, 0, 0, 0)
                    texture = Gdk.MemoryTexture.new(
                        pixbuf.get_width(),
                        pixbuf.get_height(),
                        Gdk.MemoryFormat.R8G8B8A8,
                        pixbuf.read_pixel_bytes(),
                        pixbuf.get_rowstride(),
                    )
                    return texture, pixbuf.get_rowstride() * pixbuf.get_height()
            except GLib.Error:
                if not closed:
                    try:
                        loader.close()
                    except GLib.Error:
                        pass
        texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(raw))
        return texture, texture.get_width() * texture.get_height() * 4

    def _store_texture(self, key: tuple[str, int, int], texture: Gdk.Paintable, n_bytes: int):
        existing = self.textures.pop(key, None)
        if existing is not None:
            self.texture_bytes -= existing[1]
        self.textures[key] = (texture, n_bytes)
        self.texture_bytes += n_bytes
        while self.texture_bytes > TEXTURE_CACHE_BYTES and len(self.textures) > 1:
            _, (_, evicted_bytes) = self.textures.popitem(last=False)
            self.texture_bytes -= evicted_bytes

    async def _decodePaintable(self, url: str, priority: bool = False,
                               max_width: int = 0, max_height: int = 0) -> Gdk.Paintable:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            self.decoder, self._try_cache_decode, url, max_width, max_height,
        )
        if result is None:
            raw = await self.shared(('bytes', url), lambda: self._fetch_bytes(url, priority))
            result = await loop.run_in_executor(
                self.decoder, self._decode_and_store, url, raw, max_width, max_height,
            )
        texture, n_bytes = result
        self._store_texture((url, max_width, max_height), texture, n_bytes)
        return texture

    async def getPaintable(self, url: str, priority: bool = False,
                           max_width: int = 0, max_height: int = 0) -> Gdk.Paintable:
        texture = self.cachedTexture(url, max_width, max_height)
        if texture is not None:
            return texture
        return await self.shared(
            ('texture', url, max_width, max_height),
            lambda: self._decodePaintable(url, priority, max_width, max_height),
        )

    def cachedTexture(self, url: str, max_width: int = 0, max_height: int = 0):
        key = (url, max_width, max_height)
        entry = self.textures.get(key)
        if entry is not None:
            self.textures.move_to_end(key)
            return entry[0]
        return None

    def _enqueue_apply(self, item: GObject.Object, target: str, texture: Gdk.Paintable):
        if self._closed:
            return
        if self._scroll_paused:
            self._apply_queue[(item, target)] = texture
            return
        if self._apply_budget > 0 and not self._apply_queue:
            self._apply_budget -= 1
            item.set_property(target, texture)
        else:
            self._apply_queue[(item, target)] = texture
        if not self._apply_source:
            self._apply_source = GLib.timeout_add(
                APPLY_INTERVAL_MS,
                self._flush_apply_queue,
                priority=GLib.PRIORITY_DEFAULT_IDLE,
            )

    def _flush_apply_queue(self):
        if self._scroll_paused or self._closed:
            self._apply_source = 0
            return GLib.SOURCE_REMOVE
        applied = 0
        while self._apply_queue and applied < APPLY_BATCH_SIZE:
            (item, target), texture = self._apply_queue.popitem(last=False)
            item.set_property(target, texture)
            applied += 1
        if self._apply_queue:
            return GLib.SOURCE_CONTINUE
        if applied > 0:
            self._apply_budget = APPLY_BATCH_SIZE - applied
            return GLib.SOURCE_CONTINUE
        self._apply_budget = APPLY_BATCH_SIZE
        self._apply_source = 0
        return GLib.SOURCE_REMOVE

    async def loadInto(self, item: GObject.Object, url: str, target: str, priority: bool = False,
                       max_width: int = 0, max_height: int = 0):
        try:
            texture = await self.getPaintable(url, priority, max_width=max_width, max_height=max_height)
            if priority:
                item.set_property(target, texture)
            else:
                self._enqueue_apply(item, target, texture)
        except asyncio.CancelledError:
            raise
        except httpx.HTTPStatusError as error:
            if not (400 <= error.response.status_code < 500):
                print(f"image failed: {url}: {error}")
        except Exception as error:
            print(f"image failed: {url}: {error}")

    def load(self, item: GObject.Object, url_property: str = "poster", target: str = "paintable",
             priority: bool = False, max_width: int = 0, max_height: int = 0):
        url = item.get_property(url_property)
        if not url or url in self._failed_urls or item.get_property(target) is not None:
            return None
        cached = self.cachedTexture(url, max_width, max_height)
        if cached is not None:
            item.set_property(target, cached)
            return None
        task = asyncio.create_task(
            self.loadInto(item, url, target, priority, max_width=max_width, max_height=max_height)
        )
        if not priority and hasattr(task, "set_priority"):
            task.set_priority(GLib.PRIORITY_DEFAULT_IDLE)
        return task

    def startThumbnail(self, item: GObject.Object, url_property: str = "poster", target: str = "paintable",
                       priority: bool = False, max_width: int = 0, max_height: int = 0):
        key = (item, target)
        self.users[key] = self.users.get(key, 0) + 1
        return self.load(item, url_property, target, priority, max_width=max_width, max_height=max_height)

    def stopThumbnail(self, item: GObject.Object, task, target: str = "paintable"):
        if task:
            task.cancel()
        key = (item, target)
        count = self.users.get(key, 0) - 1
        if count > 0:
            self.users[key] = count
            return
        self.users.pop(key, None)
        self._apply_queue.pop(key, None)
        item.set_property(target, None)
