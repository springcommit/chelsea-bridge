from gi.repository import GObject

from . import models
from .integration import Integration


class MediaHub(GObject.Object):
    __gtype_name__ = "ChelseaMediaHub"

    def __init__(self, primary: Integration, secondary: list[Integration] | None = None):
        super().__init__()
        self.primary = primary
        self.secondary = list(secondary or [])

    @property
    def sources(self) -> list[Integration]:
        return self.secondary + [self.primary]

    def for_meta(self, meta_id: str) -> Integration:
        for source in self.secondary:
            if source.owns_meta(meta_id):
                return source
        return self.primary

    def for_catalog(self, catalog: models.Catalog) -> Integration:
        for source in self.secondary:
            if source.owns_catalog(catalog):
                return source
        return self.primary

    def continue_watching(self) -> list[models.LibraryItem]:
        newest_first = []
        for source in self.sources:
            newest_first.extend(source.continueWatching())
        newest_first.sort(key=lambda item: item.last_watched, reverse=True)
        items = []
        seen = set()
        for item in newest_first:
            key = item.imdb_id or item.id
            if key not in seen:
                seen.add(key)
                items.append(item)
        return items

    def next_up(self) -> list[models.LibraryItem]:
        items = []
        for source in self.sources:
            items.extend(source.nextUp())
        return items

    def remove_from_watched(self, meta: models.Meta):
        owner = self.for_meta(meta.id)
        owner.runInBackground(owner.removeFromWatched(meta))
        match_key = meta.imdb_id or meta.id
        if not match_key:
            return
        for source in self.sources:
            if source is owner:
                continue
            for item in source.continueWatching() + source.nextUp():
                if (item.imdb_id or item.id) == match_key and item.meta is not None:
                    source.runInBackground(source.removeFromWatched(item.meta))
                    break

    def board_catalogs(self) -> list[models.Catalog]:
        return [catalog for source in self.sources for catalog in source.boardCatalogs()]

    def featured_catalog(self) -> models.Catalog | None:
        catalogs = self.primary.boardCatalogs()
        return catalogs[0] if catalogs else None

    def search_catalogs(self) -> list[models.Catalog]:
        return [catalog for source in self.sources for catalog in source.searchCatalogs()]

    def parse_link(self, uri: str) -> dict | None:
        for source in self.sources:
            parsed = source.parseLink(uri)
            if parsed is not None:
                return parsed
        return None

    def use_profile(self, profile: dict):
        for source in self.sources:
            source.useProfile(profile)

    def refresh_ready(self):
        for source in self.sources:
            if source.ready:
                source.runInBackground(source.refresh())

    def close(self):
        for source in self.sources:
            source.close()
