from enum import Enum, auto
from gettext import gettext as _

from ...core.formats import rate_text
from ...integrations import EngineError

END_MARGIN_S = 10
MAX_RELOADS = 3
MAX_FALLBACKS = 3


def stream_key(stream) -> str:
    if stream.info_hash:
        return f"{stream.info_hash}:{stream.file_index}"
    return stream.url


class SessionState(Enum):
    IDLE = auto()
    RESOLVING = auto()
    LOADING = auto()
    PLAYING = auto()
    RECONNECTING = auto()
    FAILING_OVER = auto()
    ERROR = auto()


class StreamSession:

    def __init__(self, integration, engine, start_engine, meta_type: str, video_id: str,
                 stream, tracked: bool):
        self.integration = integration
        self.engine = engine
        self.start_engine = start_engine
        self.meta_type = meta_type
        self.video_id = video_id
        self.stream = stream
        self.tracked = tracked
        self.state = SessionState.IDLE
        self.url = ""
        self.stream_id = ""
        self.has_played = False
        self.reloads = 0
        self.reload_position = 0.0
        self.fallbacks = 0
        self.tried_streams = set()

    def reset_for_video(self, video_id: str, stream):
        self.stop_stream()
        self.video_id = video_id
        self.stream = stream
        self.url = ""
        self.has_played = False
        self.reloads = 0
        self.reload_position = 0.0
        self.fallbacks = 0
        self.tried_streams = set()
        self.state = SessionState.IDLE

    def mark_played(self):
        self.has_played = True
        self.state = SessionState.PLAYING

    async def resolve_url(self, on_status=None) -> str:
        self.state = SessionState.RESOLVING
        stream = self.stream
        if not stream.is_torrent:
            self.url = stream.url
            self.has_played = False
            self.state = SessionState.LOADING
            return self.url
        if not self.start_engine():
            self.state = SessionState.ERROR
            raise EngineError(self.engine.error)
        if on_status is not None:
            on_status(_("Connecting to Peers"))
        file_index = stream.file_index if stream.file_index >= 0 else None
        info = await self.engine.stream(stream.info_hash, file_index, stream.trackers, stream.filename)
        self.stream_id = info["stream_id"]
        self.url = info["url"]
        self.has_played = False
        self.state = SessionState.LOADING
        return self.url

    def stop_stream(self):
        if self.stream_id:
            self.engine.stopStream(self.stream_id)
            self.stream_id = ""

    def plan_reconnect(self, position: float) -> tuple[str, float | str]:
        if position - self.reload_position < END_MARGIN_S:
            self.reloads += 1
        else:
            self.reloads = 1
        self.reload_position = position
        if self.reloads > MAX_RELOADS:
            self.state = SessionState.ERROR
            return ("error", _("The stream keeps stopping at this point"))
        self.state = SessionState.RECONNECTING
        return ("reconnect", position)

    def decide_error_recovery(self, detail: str, position: float) -> tuple[str, float | str]:
        if self.has_played:
            return self.plan_reconnect(position)
        if self.fallbacks < MAX_FALLBACKS and self.tracked:
            self.fallbacks += 1
            self.state = SessionState.FAILING_OVER
            return ("failover", detail)
        self.state = SessionState.ERROR
        return ("error", detail)

    def decide_eof(self, position: float, duration: float) -> tuple[str, float | str | None]:
        if duration - position > END_MARGIN_S:
            return self.plan_reconnect(position)
        return ("ended", None)

    async def next_stream(self):
        self.tried_streams.add(stream_key(self.stream))
        self.stop_stream()
        async for _source, streams in self.integration.iterStreams(self.meta_type, self.video_id):
            for stream in streams:
                if stream.is_external or stream_key(stream) in self.tried_streams:
                    continue
                if stream.source_id == self.stream.source_id:
                    return stream
        return None

    def status_detail(self, cache_percent: int | None) -> str:
        parts = []
        if self.stream.is_torrent and self.engine.available:
            parts.append(_("{} peers").format(self.engine.peers))
            parts.append(rate_text(self.engine.download_rate))
        if cache_percent is not None:
            parts.append(f"{cache_percent}%")
        return " · ".join(parts)
