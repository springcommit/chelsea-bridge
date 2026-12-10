import asyncio

from .segments import chapter_segments, introdb_segments

UP_NEXT_LEAD_S = 30


class SkipCoordinator:

    def __init__(self, settings, skip_button, skip_content, up_next, on_seek, on_up_next=None):
        self.settings = settings
        self.skip_button = skip_button
        self.skip_content = skip_content
        self.up_next = up_next
        self.on_seek = on_seek
        self.on_up_next = on_up_next

        self.segments = []
        self.has_credits = False
        self.segments_from_introdb = False
        self.current_segment = None
        self.up_next_done = False
        self.segments_task = None

    def _set_segments(self, segments: list):
        self.segments = segments
        self.has_credits = any(item.kind == "credits" for item in segments)

    def start_segments(self, imdb_id: str, season: int, episode: int,
                       get_chapters, get_duration):
        self.cancel_segments()
        self._set_segments([])
        self.segments_from_introdb = False
        self.current_segment = None
        self.skip_button.set_visible(False)
        if not self.settings.get_boolean("skip-segments"):
            return
        self.segments_task = asyncio.create_task(
            self._load_segments(imdb_id, season, episode, get_chapters, get_duration))

    async def _load_segments(self, imdb_id: str, season: int, episode: int,
                             get_chapters, get_duration):
        try:
            found = await introdb_segments(imdb_id, season, episode)
        except asyncio.CancelledError:
            raise
        finally:
            if self.segments_task is asyncio.current_task():
                self.segments_task = None
        if found:
            self._set_segments(found)
            self.segments_from_introdb = True
        else:
            self.use_chapter_segments(get_chapters(), get_duration())

    def use_chapter_segments(self, chapters: list, duration: float):
        if self.segments_from_introdb or not self.settings.get_boolean("skip-segments"):
            return
        self._set_segments(chapter_segments(chapters, duration))

    def on_position(self, position: float, duration: float, next_episode):
        segment = None
        for item in self.segments:
            if item.contains(position):
                segment = item
        if self.should_show_up_next(position, duration, segment, next_episode):
            self.up_next_done = True
            self.up_next.start(next_episode)
            if self.on_up_next is not None:
                self.on_up_next(next_episode)
        if segment is not None and segment.kind == "credits" and self.up_next.get_visible():
            segment = None
        visible = segment is not None
        if self.skip_button.get_visible() != visible:
            self.skip_button.set_visible(visible)
        if segment is not self.current_segment:
            self.current_segment = segment
            if segment is not None:
                self.skip_content.set_label(segment.label)

    def should_show_up_next(self, position: float, duration: float, segment, next_episode) -> bool:
        if self.up_next_done or next_episode is None or duration <= UP_NEXT_LEAD_S * 2:
            return False
        if segment is not None and segment.kind == "credits":
            return True
        return not self.has_credits and duration - position <= UP_NEXT_LEAD_S

    def skip_current(self):
        if self.current_segment is not None:
            self.on_seek(self.current_segment.end)
            self.skip_button.set_visible(False)

    def cancel_segments(self):
        if self.segments_task:
            self.segments_task.cancel()
            self.segments_task = None

    def reset(self):
        self.cancel_segments()
        self._set_segments([])
        self.segments_from_introdb = False
        self.current_segment = None
        self.up_next_done = False
        self.up_next.close()
        self.skip_button.set_visible(False)

    def close(self):
        self.reset()
