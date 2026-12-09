import asyncio
from gettext import gettext as _

from gi.repository import Adw, Gio, Gtk

from ...components import Grid
from ...components.dropdowns import make_shrinkable
from ...core.formats import type_title
from ...integrations import models

ALL_GENRES = _("All Genres")


def string_list(items: list[str]) -> Gtk.StringList:
    return Gtk.StringList.new(items)


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/discover/page.ui')
class DiscoverPage(Adw.Bin):
    __gtype_name__ = "ChelseaDiscoverPage"

    stack = Gtk.Template.Child()
    empty_page = Gtk.Template.Child()
    type_dropdown = Gtk.Template.Child()
    catalog_dropdown = Gtk.Template.Child()
    genre_dropdown = Gtk.Template.Child()
    grid = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        make_shrinkable(self.type_dropdown, self.catalog_dropdown, self.genre_dropdown)
        app = Gio.Application.get_default()
        self.stremio = app.stremio
        self.store = Gio.ListStore(item_type=models.Meta)
        self.grid.bind_model(self.store)
        self.types = []
        self.catalogs = []
        self.genres = []
        self.seen = set()
        self.updating = False
        self.load_task = None
        self.exhausted = False
        self._dirty = True

        self.stremio.connect("notify::addons-revision", lambda *args: self.on_source_changed())
        self.stremio.connect("notify::ready", lambda *args: self.on_source_changed())
        self.connect("map", self.on_map)

    def on_source_changed(self):
        if self.get_mapped():
            self._dirty = False
            self.refresh_types()
        else:
            self._dirty = True

    def on_map(self, widget):
        if self._dirty:
            self._dirty = False
            self.refresh_types()

    @property
    def catalog(self) -> models.Catalog | None:
        index = self.catalog_dropdown.get_selected()
        if 0 <= index < len(self.catalogs):
            return self.catalogs[index]
        return None

    @property
    def genre(self) -> str:
        index = self.genre_dropdown.get_selected()
        if 0 <= index < len(self.genres):
            return self.genres[index]
        return ""

    @property
    def meta_type(self) -> str | None:
        index = self.type_dropdown.get_selected()
        if 0 <= index < len(self.types):
            return self.types[index]
        return None

    def refresh_types(self, reload: bool = True):
        if not self.stremio.ready:
            return
        types = self.stremio.catalogTypes()
        if types != self.types:
            chosen = self.meta_type
            self.updating = True
            self.types = types
            self.type_dropdown.set_model(string_list([type_title(item) for item in types]))
            self.type_dropdown.set_selected(types.index(chosen) if chosen in types else 0)
            self.updating = False
        self.refresh_catalogs(reload=reload)

    def refresh_catalogs(self, reload: bool = True):
        previous = self.catalog
        catalogs = self.stremio.browseCatalogs()
        catalogs = [catalog for catalog in catalogs if catalog.type == self.meta_type]
        keys = [catalog.key for catalog in catalogs]
        if keys != [catalog.key for catalog in self.catalogs]:
            self.updating = True
            self.catalogs = catalogs
            labels = [f"{catalog.title} ({catalog.source_name})" for catalog in catalogs]
            self.catalog_dropdown.set_model(string_list(labels))
            chosen = previous.key if previous is not None else None
            self.catalog_dropdown.set_selected(keys.index(chosen) if chosen in keys else 0)
            self.updating = False
        else:
            self.catalogs = catalogs
        current = self.catalog
        same_catalog = previous is not None and current is not None and previous.key == current.key
        self.refresh_genres(reload=not same_catalog, allow_reload=reload)

    def refresh_genres(self, reload: bool = True, allow_reload: bool = True):
        chosen = self.genre
        catalog = self.catalog
        genres = list(catalog.genres or []) if catalog else []
        genres = genres if catalog and catalog.genre_required else [""] + genres
        if genres != self.genres:
            self.updating = True
            self.genres = genres
            self.genre_dropdown.set_model(string_list([genre or ALL_GENRES for genre in genres]))
            self.genre_dropdown.set_selected(genres.index(chosen) if chosen in genres else 0)
            self.genre_dropdown.set_visible(len(genres) > 1)
            self.updating = False
        if allow_reload and (reload or self.genre != chosen):
            self.reload()

    def select_catalog(self, key: str):
        if self._dirty:
            self._dirty = False
            self.refresh_types(reload=False)
        for catalog in self.stremio.browseCatalogs():
            if catalog.key != key:
                continue
            if catalog.type in self.types and self.meta_type != catalog.type:
                self.updating = True
                self.type_dropdown.set_selected(self.types.index(catalog.type))
                self.updating = False
                self.refresh_catalogs(reload=False)
            for index, item in enumerate(self.catalogs):
                if item.key == key:
                    if self.catalog_dropdown.get_selected() != index:
                        self.catalog_dropdown.set_selected(index)
                    else:
                        self.refresh_genres(reload=True)
                    return
            return

    def reload(self):
        if self.load_task:
            self.load_task.cancel()
        self.store.remove_all()
        self.seen.clear()
        self.exhausted = False
        self.grid.scroll_to_top()
        if self.catalog is None:
            self.empty_page.set_description(_("Install an addon that provides catalogs"))
            self.stack.set_visible_child_name("empty")
            return
        self.stack.set_visible_child_name("loading")
        self.load_task = asyncio.create_task(self.load_page())

    async def load_page(self):
        catalog = self.catalog
        try:
            metas = await self.stremio.getCatalog(catalog, skip=self.store.get_n_items(), genre=self.genre)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"discover: {error}")
            metas = []
            if self.store.get_n_items() == 0:
                self.empty_page.set_description(_("Could not load this catalog"))
        self.load_task = None

        fresh = [meta for meta in metas if meta.id not in self.seen]
        self.seen.update(meta.id for meta in fresh)
        self.store.splice(self.store.get_n_items(), 0, fresh)
        if not fresh or not catalog.pageable:
            self.exhausted = True
        if self.store.get_n_items():
            self.stack.set_visible_child_name("grid")
        else:
            self.stack.set_visible_child_name("empty")

    @Gtk.Template.Callback()
    def on_type_changed(self, dropdown, pspec):
        if not self.updating:
            self.refresh_catalogs()

    @Gtk.Template.Callback()
    def on_catalog_changed(self, dropdown, pspec):
        if not self.updating:
            self.refresh_genres()

    @Gtk.Template.Callback()
    def on_genre_changed(self, dropdown, pspec):
        if not self.updating:
            self.reload()

    @Gtk.Template.Callback()
    def on_load_more(self, grid):
        if self.load_task is None and not self.exhausted and self.catalog is not None:
            self.load_task = asyncio.create_task(self.load_page())
