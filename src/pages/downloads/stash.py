import asyncio
from gettext import gettext as _

from gi.repository import Adw, Gio, Gtk

from ...components import Grid
from ...integrations import models
from ...integrations.jellyfin import PAGE_SIZE
from .stash_filters import DEFAULT_FILTERS, StashFilters, copy_filters


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/downloads/stash.ui')
class StashPage(Adw.Bin):
    __gtype_name__ = "ChelseaStashPage"

    search_bar = Gtk.Template.Child()
    search_entry = Gtk.Template.Child()
    stack = Gtk.Template.Child()
    grid = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.jellyfin = Gio.Application.get_default().jellyfin
        self.filters = copy_filters(DEFAULT_FILTERS)
        self.store = Gio.ListStore(item_type=models.Meta)
        self.grid.bind_model(
            self.store,
            on_remove=self.on_remove_watched,
            can_remove=lambda item: self.filters["watched"] == "IsPlayed",
            remove_tooltip=_("Remove from Watched"),
        )
        self.task = None
        self.exhausted = False
        self._dirty = True
        self._loaded = False
        self.jellyfin.connect("notify::serverStarting", lambda *args: self.update_state())
        self.jellyfin.connect("notify::library-revision", lambda *args: self.on_library_changed())
        self.connect("map", self.on_map)

    def on_library_changed(self):
        if self.get_mapped():
            self._dirty = False
            self.refresh()
        else:
            self._dirty = True

    def on_map(self, widget):
        if not self._loaded:
            self._loaded = True
            self._dirty = False
            self.reload()
        elif self._dirty:
            self._dirty = False
            self.refresh()

    def searching(self) -> bool:
        return bool(self.search_entry.get_text().strip()) or self.filters != DEFAULT_FILTERS

    def update_state(self):
        if self.store.get_n_items():
            name = "grid"
        elif self.jellyfin.serverStarting and not self.searching():
            name = "starting"
        elif self.task is not None:
            name = "loading"
        elif self.searching():
            name = "no-results"
        else:
            name = "empty"
        self.stack.set_visible_child_name(name)
        self.search_bar.set_visible(name == "grid" or self.searching())

    def reload(self):
        if self.task is not None:
            self.task.cancel()
        self.store.remove_all()
        self.exhausted = False
        self.grid.scroll_to_top()
        self.task = asyncio.create_task(self.load_page())
        self.update_state()

    def refresh(self):
        if self.task is not None or self.filters["sort"] == "Random":
            return
        self.task = asyncio.create_task(self.load_page(replace=True))

    async def load_page(self, replace: bool = False):
        query = self.search_entry.get_text().strip()
        count = self.store.get_n_items()
        skip = 0 if replace else count
        limit = max(PAGE_SIZE, count) if replace else PAGE_SIZE
        try:
            metas = await self.jellyfin.findItems(query, self.filters, skip, limit)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"stash: {error}")
            metas = None
        self.task = None
        if metas is not None:
            if not replace:
                self.store.splice(count, 0, metas)
            elif [meta.id for meta in metas] != [meta.id for meta in self.store]:
                self.store.splice(0, count, metas)
            self.exhausted = len(metas) < limit
        self.update_state()

    async def open_filters(self):
        try:
            options = await self.jellyfin.filterOptions()
        except Exception as error:
            print(f"stash: no filter options: {error}")
            options = {}
        dialog = StashFilters(options, self.filters)
        dialog.connect("applied", self.on_filters_applied)
        dialog.present(self)

    def on_filters_applied(self, dialog, filters):
        self.filters = filters
        self.reload()

    def on_remove_watched(self, meta: models.Meta):
        found, position = self.store.find(meta)
        if found:
            self.store.remove(position)
            self.update_state()
        self.jellyfin.runInBackground(self.jellyfin.removeFromWatched(meta))

    @Gtk.Template.Callback()
    def on_search_changed(self, entry):
        self.reload()

    @Gtk.Template.Callback()
    def on_filter_clicked(self, button):
        asyncio.create_task(self.open_filters())

    @Gtk.Template.Callback()
    def on_load_more(self, grid):
        if self.task is None and not self.exhausted:
            self.task = asyncio.create_task(self.load_page())
