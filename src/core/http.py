import asyncio
import importlib.util
import threading

import httpx

from .constants import HEADERS

HTTP2_AVAILABLE = importlib.util.find_spec("h2") is not None

_shared_client = None
_http_loop: asyncio.AbstractEventLoop | None = None
_http_thread: threading.Thread | None = None
_http_lock = threading.Lock()


def _run_http_loop(loop: asyncio.AbstractEventLoop) -> None:
    loop.run_forever()


def _ensure_http_loop() -> asyncio.AbstractEventLoop:
    global _http_loop, _http_thread
    loop = _http_loop
    if loop is not None and not loop.is_closed():
        return loop
    with _http_lock:
        if _http_loop is None or _http_loop.is_closed():
            loop = asyncio.DefaultEventLoopPolicy().new_event_loop()
            thread = threading.Thread(
                target=_run_http_loop,
                args=(loop,),
                name="chelsea-http",
                daemon=True,
            )
            thread.start()
            _http_loop = loop
            _http_thread = thread
        return _http_loop


class BackgroundAsyncClient:
    """Async HTTP client proxy running httpx on a dedicated background asyncio thread.

    Keeping network I/O and TLS off PyGObject's GLibEventLoop prevents socket
    callbacks (G_PRIORITY_DEFAULT) from starving GTK4's frame clock
    (GDK_PRIORITY_REDRAW).
    """

    def __init__(self, *, retries: int = 0, **kwargs) -> None:
        self._retries = retries
        self._kwargs = kwargs
        self._client: httpx.AsyncClient | None = None
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _get_client(self) -> httpx.AsyncClient:
        if self._closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        if self._client is None:
            kwargs = dict(self._kwargs)
            if self._retries and "transport" not in kwargs:
                transport_kwargs = {
                    "retries": self._retries,
                    "http2": kwargs.pop("http2", HTTP2_AVAILABLE),
                }
                if "limits" in kwargs:
                    transport_kwargs["limits"] = kwargs.pop("limits")
                kwargs["transport"] = httpx.AsyncHTTPTransport(**transport_kwargs)
            self._client = httpx.AsyncClient(**kwargs)
        return self._client

    async def _run_request(self, method: str, url, **kwargs) -> httpx.Response:
        client = self._get_client()
        return await client.request(method, url, **kwargs)

    async def request(self, method: str, url, **kwargs) -> httpx.Response:
        if self._closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        bg_loop = _ensure_http_loop()
        main_loop = asyncio.get_running_loop()
        cfut = asyncio.run_coroutine_threadsafe(self._run_request(method, url, **kwargs), bg_loop)
        fut = asyncio.wrap_future(cfut, loop=main_loop)
        try:
            return await fut
        except asyncio.CancelledError:
            cfut.cancel()
            raise

    async def get(self, url, **kwargs) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url, **kwargs) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def put(self, url, **kwargs) -> httpx.Response:
        return await self.request("PUT", url, **kwargs)

    async def delete(self, url, **kwargs) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)

    async def head(self, url, **kwargs) -> httpx.Response:
        return await self.request("HEAD", url, **kwargs)

    async def _aclose_on_bg(self) -> None:
        client = self._client
        self._client = None
        if client is not None and not client.is_closed:
            await client.aclose()

    async def aclose(self) -> None:
        self._closed = True
        loop = _http_loop
        if loop is None or loop.is_closed() or self._client is None:
            return
        main_loop = asyncio.get_running_loop()
        cfut = asyncio.run_coroutine_threadsafe(self._aclose_on_bg(), loop)
        await asyncio.wrap_future(cfut, loop=main_loop)

    def close_background(self) -> None:
        self._closed = True
        loop = _http_loop
        if loop is None or loop.is_closed() or self._client is None:
            return
        cfut = asyncio.run_coroutine_threadsafe(self._aclose_on_bg(), loop)
        cfut.add_done_callback(lambda f: None if f.cancelled() else f.exception())


def create_async_client(*, background: bool = True, retries: int = 0, **kwargs):
    """Create a configured async HTTP client with optional HTTP/2 support."""
    kwargs.setdefault("http2", HTTP2_AVAILABLE)
    kwargs.setdefault("follow_redirects", True)
    if "headers" not in kwargs:
        kwargs["headers"] = HEADERS
    if background:
        return BackgroundAsyncClient(retries=retries, **kwargs)
    if retries and "transport" not in kwargs:
        transport_kwargs = {
            "retries": retries,
            "http2": kwargs.pop("http2", HTTP2_AVAILABLE),
        }
        if "limits" in kwargs:
            transport_kwargs["limits"] = kwargs.pop("limits")
        kwargs["transport"] = httpx.AsyncHTTPTransport(**transport_kwargs)
    return httpx.AsyncClient(**kwargs)


def shared_client():
    """Return a shared async HTTP client for lightweight auxiliary requests."""
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        _shared_client = create_async_client(
            limits=httpx.Limits(max_connections=8),
            timeout=httpx.Timeout(10.0),
        )
    return _shared_client


def close_client(client) -> None:
    """Best-effort async close for an async HTTP client during shutdown."""
    if client is None or client.is_closed:
        return
    if isinstance(client, BackgroundAsyncClient):
        client.close_background()
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if loop.is_closed():
        return
    task = loop.create_task(client.aclose())
    task.add_done_callback(lambda t: None if t.cancelled() else t.exception())


def close_shared_client() -> None:
    """Close and clear the shared auxiliary HTTP client."""
    global _shared_client
    client, _shared_client = _shared_client, None
    close_client(client)
