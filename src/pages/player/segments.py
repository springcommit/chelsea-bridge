from gettext import gettext as _

import httpx

from ...core.http import shared_client

INTRODB_URL = "https://api.introdb.app/segments"
TIMEOUT_S = 10
CHAPTER_KINDS = {
    "intro": ("intro", "opening", "op", "opening credits"),
    "recap": ("recap", "previously", "previously on"),
    "credits": ("credits", "ending", "ed", "outro", "end credits", "closing credits"),
}
INTRODB_KINDS = {"intro": "intro", "recap": "recap", "outro": "credits"}


class Segment:

    def __init__(self, kind: str, start: float, end: float):
        self.kind = kind
        self.start = start
        self.end = end

    @property
    def label(self) -> str:
        if self.kind == "intro":
            return _("Skip Intro")
        if self.kind == "recap":
            return _("Skip Recap")
        return _("Skip Credits")

    def contains(self, position: float) -> bool:
        return self.start <= position < self.end


async def introdb_segments(imdb_id: str, season: int = 0, episode: int = 0) -> list[Segment]:
    if not imdb_id.startswith("tt"):
        return []
    params = {"imdb_id": imdb_id}
    if season or episode:
        params.update(season=season, episode=episode)
    else:
        params["is_movie"] = "true"
    try:
        client = shared_client()
        response = await client.get(INTRODB_URL, params=params, timeout=TIMEOUT_S)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as error:
        print(f"player: no skip times for {imdb_id}: {error}")
        return []
    segments = []
    for name, kind in INTRODB_KINDS.items():
        part = data.get(name) or {}
        start, end = part.get("start_sec"), part.get("end_sec")
        if start is not None and end is not None and end > start:
            segments.append(Segment(kind, float(start), float(end)))
    return segments


def chapter_kind(title: str) -> str:
    title = (title or "").strip().lower()
    for kind, names in CHAPTER_KINDS.items():
        if title in names:
            return kind
    return ""


def chapter_segments(chapters: list, duration: float) -> list[Segment]:
    segments = []
    for index, chapter in enumerate(chapters):
        kind = chapter_kind(chapter.get("title"))
        if not kind:
            continue
        start = chapter.get("time", 0)
        end = chapters[index + 1].get("time", duration) if index + 1 < len(chapters) else duration
        if end > start:
            segments.append(Segment(kind, start, end))
    return segments
