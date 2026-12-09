import asyncio
import importlib.util

import httpx

from .constants import HEADERS

HTTP2_AVAILABLE = importlib.util.find_spec("h2") is not None

_shared_client: httpx.AsyncClient | None = None


def create_async_client(**kwargs) -> httpx.AsyncClient:
    """Create a configured ``httpx.AsyncClient`` with optional HTTP/2 support."""
    kwargs.setdefault("http2", HTTP2_AVAILABLE)
    kwargs.setdefault("follow_redirects", True)
    if "headers" not in kwargs:
        kwargs["headers"] = HEADERS
    return httpx.AsyncClient(**kwargs)


def shared_client() -> httpx.AsyncClient:
    """Return a shared async HTTP client for lightweight auxiliary requests."""
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        _shared_client = create_async_client(
            limits=httpx.Limits(max_connections=8),
            timeout=httpx.Timeout(10.0),
        )
    return _shared_client


def close_client(client: httpx.AsyncClient | None) -> None:
    """Best-effort async close for an ``httpx.AsyncClient`` during shutdown."""
    if client is None or client.is_closed:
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
