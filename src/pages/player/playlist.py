class EpisodeNavigator:

    def __init__(self, episodes: list, video, video_id: str):
        self.episodes = list(episodes)
        self._indices = {item.id: i for i, item in enumerate(self.episodes)}
        self.video = video
        self.video_id = video_id
        self._index = self._indices.get(video_id)

    @property
    def has_episodes(self) -> bool:
        return bool(self.episodes)

    def index(self) -> int | None:
        return self._index

    @property
    def can_previous(self) -> bool:
        index = self.index()
        return index is not None and index > 0

    @property
    def can_next(self) -> bool:
        index = self.index()
        return index is not None and index + 1 < len(self.episodes)

    def episode_at(self, offset: int):
        index = self.index()
        if index is None or not (0 <= index + offset < len(self.episodes)):
            return None
        return self.episodes[index + offset]

    def next_episode(self):
        return self.episode_at(1)

    def set_current(self, video):
        self.video = video
        self.video_id = video.id
        self._index = self._indices.get(video.id)

    async def pick_stream(self, integration, meta_type: str, video, current_stream):
        fallback = None
        same_source = None
        async for _source, streams in integration.iterStreams(meta_type, video.id):
            for stream in streams:
                if stream.is_external:
                    continue
                if current_stream.binge_group and stream.binge_group == current_stream.binge_group:
                    return stream
                if same_source is None and stream.source_id == current_stream.source_id:
                    same_source = stream
                if fallback is None:
                    fallback = stream
        return same_source or fallback
