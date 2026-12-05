import asyncio
from gettext import gettext as _

from gi.repository import Adw, Gio, GLib, Gtk

from ...components import Hero, Row
from ...components.cards import open_meta
from ...formats import catalog_title
from ...integrations import models

MAX_CONCURRENT = 4
CAROUSEL_SIZE = 6
CAROUSEL_INTERVAL_S = 8
CAROUSEL_HEIGHT = 320
ROW_LIMIT = 20


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/home/page.ui')
class HomePage(Adw.Bin):
    __gtype_name__ = "ChelseaHomePage"

    stack = Gtk.Template.Child()
    rows_box = Gtk.Template.Child()
    carousel_revealer = Gtk.Template.Child()
    carousel = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        app = Gio.Application.get_default()
        self.stremio = app.stremio
        self.jellyfin = app.jellyfin
        self.continue_row = Row(_("Continue Watching"), get_meta=lambda item: item.meta,
                                item_type=models.LibraryItem)
        self.next_up_row = Row(_("Next Up"), get_meta=lambda item: item.meta, item_type=models.LibraryItem)
        self.rows_box.append(self.continue_row)
        self.rows_box.append(self.next_up_row)
        self.rows = []
        self.featured_key = None
        self.waiting_rows = []
        self.limiter = asyncio.Semaphore(MAX_CONCURRENT)
        GLib.timeout_add_seconds(CAROUSEL_INTERVAL_S, self.advance_carousel)

        self.stremio.connect("notify::addons-revision", lambda *args: self.reload())
        self.stremio.connect("notify::library-revision", lambda *args: self.update_continue())
        self.stremio.connect("notify::ready", lambda *args: self.reload())
        self.jellyfin.connect("notify::ready", lambda *args: self.reload())
        self.jellyfin.connect("notify::library-revision", lambda *args: self.update_continue())
        self.jellyfin.connect("notify::catalog-revision", lambda *args: self.on_downloads_changed())
        self.reload()

    def update_continue(self):
        newest_first = self.stremio.continueWatching() + self.jellyfin.continueWatching()
        newest_first.sort(key=lambda item: item.last_watched, reverse=True)
        items = []
        seen = set()
        for item in newest_first:
            key = item.imdb_id or item.id
            if key not in seen:
                seen.add(key)
                items.append(item)
        self.continue_row.set_items(items)
        next_up = self.jellyfin.nextUp()
        self.next_up_row.set_items(next_up)
        self.next_up_row.set_visible(bool(next_up))
        self.continue_row.set_visible(bool(items))
        self.update_page()

    def update_page(self):
        if not self.stremio.ready:
            self.stack.set_visible_child_name("loading")
        elif self.rows or self.continue_row.get_visible() or self.next_up_row.get_visible():
            self.stack.set_visible_child_name("home")
        else:
            self.stack.set_visible_child_name("empty")

    def advance_carousel(self):
        pages = self.carousel.get_n_pages()
        if pages > 1 and self.get_mapped():
            index = (round(self.carousel.get_position()) + 1) % pages
            self.carousel.scroll_to(self.carousel.get_nth_page(index), True)
        return GLib.SOURCE_CONTINUE

    def sync_carousel(self, metas: list):
        while self.carousel.get_n_pages():
            page = self.carousel.get_nth_page(0)
            page.cancel()
            self.carousel.remove(page)
        for meta in [meta for meta in metas if meta.description][:CAROUSEL_SIZE]:
            self.carousel.append(self.make_hero(meta))
        self.carousel_revealer.set_reveal_child(self.carousel.get_n_pages() > 0)

    def make_hero(self, meta):
        hero = Hero(model=meta, min_height=CAROUSEL_HEIGHT, description_lines=2, compact=True)
        hero.connect("play", lambda hero: Gio.Application.get_default().activate_action(
            "play_meta", GLib.Variant("(ss)", (meta.type, meta.id))))
        hero.connect("activated", lambda hero: open_meta(meta))
        hero.connect("search-requested", lambda hero, text: Gio.Application.get_default().activate_action(
            "search_for", GLib.Variant("s", text)))
        return hero

    def make_row(self, catalog):
        from_jellyfin = catalog.source_id == "jellyfin"
        row = Row(catalog_title(catalog), show_all=not from_jellyfin)
        row.catalog = catalog
        row.integration = self.jellyfin if from_jellyfin else self.stremio
        row.task = None
        row.set_loading()
        row.connect("see-all", self.on_see_all)
        return row

    def reload(self):
        self.update_continue()
        if not self.stremio.ready:
            return
        downloaded = self.jellyfin.boardCatalogs()
        catalogs = downloaded + self.stremio.boardCatalogs()
        featured = self.stremio.boardCatalogs()[:1]
        featured_key = featured[0].key if featured else None

        existing = {row.catalog.key: row for row in self.rows}
        rows = []
        for catalog in catalogs:
            row = existing.pop(catalog.key, None)
            if row is None:
                row = self.make_row(catalog)
                row.task = asyncio.create_task(self.load_row(row))
            row.catalog = catalog
            rows.append(row)
        for row in existing.values():
            if row.task is not None:
                row.task.cancel()
            self.rows_box.remove(row)

        previous = self.next_up_row
        for row in rows:
            if row.get_parent() is None:
                self.rows_box.insert_child_after(row, previous)
            else:
                self.rows_box.reorder_child_after(row, previous)
            previous = row
        self.rows = rows

        if featured_key != self.featured_key:
            self.featured_key = featured_key
            row = next((row for row in rows if row.catalog.key == featured_key), None)
            if row is None or row.task is None:
                self.sync_carousel(list(row.store) if row is not None else [])
        self.update_page()

    def on_downloads_changed(self):
        self.reload()
        for row in self.rows:
            if row.integration is self.jellyfin and row.task is None:
                row.task = asyncio.create_task(self.load_row(row))

    async def load_row(self, row):
        try:
            async with self.limiter:
                metas = await row.integration.getCatalog(row.catalog)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            row.task = None
            row.set_error(_("Could not load this catalog"))
            print(f"catalog {row.catalog.key} failed: {error}")
            return
        row.task = None
        self.waiting_rows.append((row, metas))
        if len(self.waiting_rows) == 1:
            GLib.idle_add(self.show_next_row)

    def show_next_row(self):
        if not self.waiting_rows:
            return GLib.SOURCE_REMOVE
        row, metas = self.waiting_rows.pop(0)
        if row in self.rows:
            row.set_items(metas[:ROW_LIMIT])
            if row.catalog.key == self.featured_key:
                self.sync_carousel(metas)
        return GLib.SOURCE_CONTINUE if self.waiting_rows else GLib.SOURCE_REMOVE

    def on_see_all(self, row):
        Gio.Application.get_default().activate_action("show_catalog", GLib.Variant("s", row.catalog.key))
