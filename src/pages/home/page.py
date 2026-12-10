import asyncio
from gettext import gettext as _

from gi.repository import Adw, Gio, GLib, Gtk

from ...components import Hero, Row
from ...components.cards import open_meta
from ...core.formats import catalog_title
from ...integrations import models

MAX_CONCURRENT = 4
CAROUSEL_SIZE = 6
CAROUSEL_INTERVAL_S = 8
CAROUSEL_HEIGHT = 320
ROW_LIMIT = 20
INITIAL_ROWS = 4
PREFETCH_MARGIN_PX = 600


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/home/page.ui')
class HomePage(Adw.Bin):
    __gtype_name__ = "ChelseaHomePage"

    stack = Gtk.Template.Child()
    scroller = Gtk.Template.Child()
    rows_box = Gtk.Template.Child()
    carousel_revealer = Gtk.Template.Child()
    carousel = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        app = Gio.Application.get_default()
        self.media = app.media
        self.continue_row = Row(_("Continue Watching"), get_meta=lambda item: item.meta,
                                item_type=models.LibraryItem)
        self.next_up_row = Row(_("Next Up"), get_meta=lambda item: item.meta, item_type=models.LibraryItem)
        self.rows_box.append(self.continue_row)
        self.rows_box.append(self.next_up_row)
        self.rows = []
        self.featured_key = None
        self.waiting_rows = []
        self.limiter = asyncio.Semaphore(MAX_CONCURRENT)
        self.carousel_source = 0
        self.carousel.connect("page-changed", self.on_carousel_page_changed)
        self.connect("map", self.on_map)
        self.connect("unmap", self.on_unmap)
        self.connect("unrealize", self.on_unmap)
        vadj = self.scroller.get_vadjustment()
        vadj.connect("value-changed", lambda *args: self.load_visible_rows())
        vadj.connect("notify::page-size", lambda *args: self.load_visible_rows())

        for source in self.media.sources:
            source.connect("notify::ready", lambda *args: self.reload())
            source.connect("notify::library-revision", lambda *args: self.update_continue())
            source.connect("notify::catalog-revision",
                           lambda src, *args: self.on_source_catalogs_changed(src))
            source.connect("catalog-updated", self.on_catalog_updated)
        self.reload()

    def update_continue(self):
        items = self.media.continue_watching()
        self.continue_row.set_items(items)
        next_up = self.media.next_up()
        self.next_up_row.set_items(next_up)
        self.next_up_row.set_visible(bool(next_up))
        self.continue_row.set_visible(bool(items))
        self.update_page()

    def update_page(self):
        if not self.media.primary.ready:
            self.stack.set_visible_child_name("loading")
        elif self.rows or self.continue_row.get_visible() or self.next_up_row.get_visible():
            self.stack.set_visible_child_name("home")
        else:
            self.stack.set_visible_child_name("empty")

    def on_map(self, *args):
        if not self.carousel_source:
            self.carousel_source = GLib.timeout_add_seconds(CAROUSEL_INTERVAL_S, self.advance_carousel)
        GLib.idle_add(self._schedule_visible_rows)

    def on_unmap(self, *args):
        if self.carousel_source:
            GLib.source_remove(self.carousel_source)
            self.carousel_source = 0

    def advance_carousel(self):
        pages = self.carousel.get_n_pages()
        if pages > 1 and self.get_mapped():
            index = (round(self.carousel.get_position()) + 1) % pages
            self.carousel.scroll_to(self.carousel.get_nth_page(index), True)
        return GLib.SOURCE_CONTINUE

    def _sync_carousel_images(self, index: int):
        pages = self.carousel.get_n_pages()
        if pages <= 0:
            return
        active = {index % pages, (index + 1) % pages}
        for pos in range(pages):
            slide = self.carousel.get_nth_page(pos)
            if pos in active:
                slide.load_images()
            else:
                slide.cancel()

    def on_carousel_page_changed(self, carousel, index):
        self._sync_carousel_images(index)

    def sync_carousel(self, metas: list):
        while self.carousel.get_n_pages():
            page = self.carousel.get_nth_page(0)
            page.cancel()
            self.carousel.remove(page)
        for meta in [meta for meta in metas if meta.description][:CAROUSEL_SIZE]:
            self.carousel.append(self.make_hero(meta))
        self._sync_carousel_images(0)
        self.carousel_revealer.set_reveal_child(self.carousel.get_n_pages() > 0)

    def make_hero(self, meta):
        hero = Hero(model=meta, min_height=CAROUSEL_HEIGHT, description_lines=2, compact=True, auto_load=False)
        hero.connect("play", lambda hero: Gio.Application.get_default().activate_action(
            "play_meta", GLib.Variant("(ss)", (meta.type, meta.id))))
        hero.connect("activated", lambda hero: open_meta(meta))
        hero.connect("search-requested", lambda hero, text: Gio.Application.get_default().activate_action(
            "search_for", GLib.Variant("s", text)))
        return hero

    def make_row(self, catalog):
        integration = self.media.for_catalog(catalog)
        row = Row(catalog_title(catalog), show_all=integration.supports_see_all)
        row.catalog = catalog
        row.integration = integration
        row.task = None
        row.revalidate_task = None
        row.requested = False
        row.loaded = False
        row.set_loading()
        row.connect("see-all", self.on_see_all)
        return row

    def _start_row_load(self, row):
        if row.requested or row.task is not None:
            return
        row.requested = True
        row.task = asyncio.create_task(self.load_row(row))

    def _schedule_visible_rows(self):
        self.load_visible_rows()
        return GLib.SOURCE_REMOVE

    def load_visible_rows(self):
        if not self.rows or not self.get_mapped():
            return
        vadj = self.scroller.get_vadjustment()
        page_size = vadj.get_page_size()
        if page_size <= 0:
            return
        cutoff = vadj.get_value() + page_size + PREFETCH_MARGIN_PX
        for index, row in enumerate(self.rows):
            if row.requested or row.loaded:
                continue
            ok, bounds = row.compute_bounds(self.rows_box)
            if ok:
                if bounds.get_y() <= cutoff:
                    self._start_row_load(row)
            elif index < INITIAL_ROWS:
                self._start_row_load(row)

    def reload(self):
        self.update_continue()
        if not self.media.primary.ready:
            return
        catalogs = self.media.board_catalogs()
        featured = self.media.featured_catalog()
        featured_key = featured.key if featured is not None else None

        existing = {row.catalog.key: row for row in self.rows}
        rows = []
        for catalog in catalogs:
            row = existing.pop(catalog.key, None)
            if row is None:
                row = self.make_row(catalog)
            row.catalog = catalog
            rows.append(row)
        for row in existing.values():
            if row.task is not None:
                row.task.cancel()
            if row.revalidate_task is not None:
                row.revalidate_task.cancel()
            self.rows_box.remove(row)

        previous = self.next_up_row
        for row in rows:
            if row.get_parent() is None:
                self.rows_box.insert_child_after(row, previous)
            else:
                self.rows_box.reorder_child_after(row, previous)
            previous = row
        self.rows = rows

        for index, row in enumerate(rows):
            if not row.requested and (index < INITIAL_ROWS or row.catalog.key == featured_key):
                self._start_row_load(row)

        if featured_key != self.featured_key:
            self.featured_key = featured_key
            row = next((row for row in rows if row.catalog.key == featured_key), None)
            if row is None or (row.loaded and row.task is None):
                self.sync_carousel(list(row.store) if row is not None else [])
        self.update_page()
        GLib.idle_add(self._schedule_visible_rows)

    def on_source_catalogs_changed(self, source):
        self.reload()
        if source is self.media.primary:
            return
        for row in self.rows:
            if row.integration is source and row.task is None and (row.requested or row.loaded):
                row.requested = True
                row.task = asyncio.create_task(self.load_row(row))

    def on_catalog_updated(self, source, key: str):
        row = next(
            (item for item in self.rows if item.integration is source and item.catalog.key == key),
            None,
        )
        if row is None:
            return
        if row.revalidate_task is not None and not row.revalidate_task.done():
            row.revalidate_task.cancel()
        row.revalidate_task = asyncio.create_task(self._refresh_revalidated_row(row))

    async def _refresh_revalidated_row(self, row):
        try:
            metas = await row.integration.getCatalog(row.catalog)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"catalog {row.catalog.key} revalidation failed: {error}")
            return
        finally:
            if row.revalidate_task is asyncio.current_task():
                row.revalidate_task = None
        if row not in self.rows:
            return
        self.waiting_rows = [(waiting, items) for waiting, items in self.waiting_rows if waiting is not row]
        row.loaded = True
        row.set_items(metas[:ROW_LIMIT])
        if row.catalog.key == self.featured_key:
            new_featured = [meta for meta in metas if meta.description][:CAROUSEL_SIZE]
            current_ids = [
                self.carousel.get_nth_page(i).model.id
                for i in range(self.carousel.get_n_pages())
            ]
            if [meta.id for meta in new_featured] != current_ids:
                self.sync_carousel(metas)

    async def load_row(self, row):
        try:
            async with self.limiter:
                metas = await row.integration.getCatalog(row.catalog)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            row.task = None
            row.loaded = True
            row.set_error(_("Could not load this catalog"))
            print(f"catalog {row.catalog.key} failed: {error}")
            GLib.idle_add(self._schedule_visible_rows)
            return
        row.task = None
        row.loaded = True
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
        if self.waiting_rows:
            return GLib.SOURCE_CONTINUE
        self.load_visible_rows()
        return GLib.SOURCE_REMOVE

    def on_see_all(self, row):
        Gio.Application.get_default().activate_action("show_catalog", GLib.Variant("s", row.catalog.key))
