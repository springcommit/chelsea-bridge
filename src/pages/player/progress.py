class ProgressTracker:

    def __init__(self, integration, memory, settings, meta, video_id: str,
                 tracked: bool, from_start: bool = False):
        self.integration = integration
        self.memory = memory
        self.settings = settings
        self.meta = meta
        self.video_id = video_id
        self.tracked = tracked
        self.from_start = from_start
        self.last_saved = 0.0

    def set_video(self, video_id: str, from_start: bool = False):
        self.video_id = video_id
        self.from_start = from_start
        self.last_saved = 0.0

    def remembered_mpv_tracks(self) -> dict:
        if not self.tracked:
            return {}
        options = {}
        audio = self.memory.track(self.meta.id, "audio")
        subtitle = self.memory.track(self.meta.id, "subtitle")
        if audio:
            options["alang"] = audio
        if subtitle == "no":
            options["sid"] = "no"
        elif subtitle:
            options["slang"] = subtitle
        return options

    def resume_position(self) -> float:
        if not self.tracked or self.from_start:
            return 0.0
        item = self.integration.libraryItem(self.meta.id)
        if item and item.video_id == self.video_id and item.time_offset > 0:
            return item.time_offset / 1000
        return 0.0

    def save(self, position: float, duration: float) -> bool:
        if not self.tracked:
            return False
        if duration <= 0 or position <= 0 or abs(position - self.last_saved) < 1:
            return False
        self.last_saved = position
        self.integration.runInBackground(
            self.integration.saveProgress(self.meta, self.video_id, position, duration))
        return True

    def remember_stream(self, stream):
        if self.tracked and self.settings.get_boolean("instant-resume"):
            self.memory.remember_stream(self.meta.id, self.video_id, stream)

    def forget_stream(self):
        self.memory.forget_stream(self.meta.id)

    def remember_track(self, kind: str, track_id: str, tracks: list):
        if not self.tracked or kind not in ("audio", "subtitle"):
            return
        if track_id == "no":
            self.memory.remember_track(self.meta.id, kind, "no")
            return
        track_type = "audio" if kind == "audio" else "sub"
        for track in tracks:
            if str(track.get("id")) == track_id and track.get("type") == track_type and track.get("lang"):
                self.memory.remember_track(self.meta.id, kind, track["lang"])
                return
