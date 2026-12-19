import asyncio
import time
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
CULL_MARGIN_PX = 1000
FAST_SCROLL_PX_PER_S = 1200.0
SCROLL_SCAN_MS = 100
SCROLL_SETTLE_MS = 120
ROW_SHOW_INTERVAL_MS = 32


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
        self.images = app.images
        self.continue_row = Row(
            _("Continue Watching"),
            get_meta=lambda item: item.meta,
            item_type=models.LibraryItem,
            on_remove=self.on_remove_watched,
            remove_tooltip=_("Remove from Continue Watching"),
        )
        self.next_up_row = Row(
            _("Next Up"),
            get_meta=lambda item: item.meta,
            item_type=models.LibraryItem,
            on_remove=self.on_remove_watched,
            remove_tooltip=_("Remove from Next Up"),
        )
        self.rows_box.append(self.continue_row)
        self.rows_box.append(self.next_up_row)
        self.rows = []
        self.featured_key = None
        self.waiting_rows = []
        self.limiter = asyncio.Semaphore(MAX_CONCURRENT)
        self.carousel_source = 0
        self._scrolling = False
        self._fast_scrolling = False
        self._last_scroll_value = 0.0
        self._last_scroll_time = 0.0
        self._scroll_scan_source = 0
        self._scroll_settle_source = 0
        self._show_row_source = 0
        self._visible_rows_source = 0
        self.carousel.connect("page-changed", self.on_carousel_page_changed)
        self.connect("map", self.on_map)
        self.connect("unmap", self.on_unmap)
        self.connect("unrealize", self.on_unmap)
        vadj = self.scroller.get_vadjustment()
        vadj.connect("value-changed", self._on_scroll_changed)
        vadj.connect("notify::page-size", lambda *args: self._queue_visible_rows())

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

    def on_remove_watched(self, item: models.LibraryItem):
        if item.meta is not None:
            self.media.remove_from_watched(item.meta)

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
        self._queue_visible_rows()
        if self.waiting_rows:
            self._schedule_show_next_row()

    def on_unmap(self, *args):
        for attr in (
            "carousel_source",
            "_scroll_scan_source",
            "_scroll_settle_source",
            "_show_row_source",
            "_visible_rows_source",
        ):
            source = getattr(self, attr)
            if source:
                GLib.source_remove(source)
                setattr(self, attr, 0)
        self._scrolling = False
        self._fast_scrolling = False
        if hasattr(self.images, "set_scroll_paused"):
            self.images.set_scroll_paused(False)

    def advance_carousel(self):
        pages = self.carousel.get_n_pages()
        vadj = self.scroller.get_vadjustment()
        if pages > 1 and self.get_mapped() and vadj.get_value() < CAROUSEL_HEIGHT:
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
        row.set_placeholder()
        row.connect("see-all", self.on_see_all)
        return row

    def _start_row_load(self, row):
        if row.requested or row.task is not None:
            return
        row.requested = True
        if not row.loaded:
            row.set_loading()
        task = asyncio.create_task(self.load_row(row))
        if hasattr(task, "set_priority"):
            task.set_priority(GLib.PRIORITY_DEFAULT_IDLE)
        row.task = task

    def _queue_visible_rows(self):
        if not self._visible_rows_source:
            self._visible_rows_source = GLib.timeout_add(
                0,
                self._schedule_visible_rows,
                priority=GLib.PRIORITY_DEFAULT_IDLE,
            )

    def _schedule_visible_rows(self):
        self._visible_rows_source = 0
        self._update_culling()
        self.load_visible_rows()
        return GLib.SOURCE_REMOVE

    def _update_culling(self):
        if not self.get_mapped():
            return
        vadj = self.scroller.get_vadjustment()
        page_size = vadj.get_page_size()
        all_rows = [self.continue_row, self.next_up_row, *self.rows]
        if page_size <= 0:
            for row in all_rows:
                if not row.get_child_visible():
                    row.set_child_visible(True)
            return
        view_top = vadj.get_value()
        view_bottom = view_top + page_size
        cull_top = view_top - CULL_MARGIN_PX
        cull_bottom = view_bottom + CULL_MARGIN_PX
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        for row in all_rows:
            if not row.get_visible():
                continue
            ok, bounds = row.compute_bounds(self.rows_box)
            if not ok:
                should_show = True
            else:
                row_top = bounds.get_y()
                row_bottom = row_top + bounds.get_height()
                should_show = row_bottom >= cull_top and row_top <= cull_bottom
                if not should_show and focus is not None and (focus is row or focus.is_ancestor(row)):
                    should_show = True
            if row.get_child_visible() != should_show:
                row.set_child_visible(should_show)

    def _on_scroll_changed(self, vadj):
        now = time.monotonic()
        value = vadj.get_value()
        if self._last_scroll_time > 0.0 and abs(value - self._last_scroll_value) < 0.5:
            return
        dt = now - self._last_scroll_time
        if self._last_scroll_time > 0.0 and dt > 0.001:
            velocity = abs(value - self._last_scroll_value) / dt
            self._fast_scrolling = velocity >= FAST_SCROLL_PX_PER_S
        else:
            self._fast_scrolling = False
        self._last_scroll_value = value
        self._last_scroll_time = now

        self._scrolling = True
        if hasattr(self.images, "set_scroll_paused"):
            self.images.set_scroll_paused(True)
        if self._scroll_settle_source:
            GLib.source_remove(self._scroll_settle_source)
        self._scroll_settle_source = GLib.timeout_add(
            SCROLL_SETTLE_MS,
            self._on_scroll_settled,
            priority=GLib.PRIORITY_DEFAULT_IDLE,
        )

        self._update_culling()
        if not self._fast_scrolling and not self._scroll_scan_source:
            self._scroll_scan_source = GLib.timeout_add(
                SCROLL_SCAN_MS,
                self._on_scroll_scan,
                priority=GLib.PRIORITY_DEFAULT_IDLE,
            )

    def _on_scroll_scan(self):
        self._scroll_scan_source = 0
        if not self._fast_scrolling:
            self.load_visible_rows()
        return GLib.SOURCE_REMOVE

    def _on_scroll_settled(self):
        self._scroll_settle_source = 0
        self._scrolling = False
        self._fast_scrolling = False
        if hasattr(self.images, "set_scroll_paused"):
            self.images.set_scroll_paused(False)
        self._update_culling()
        self.load_visible_rows()
        if self.waiting_rows:
            self._schedule_show_next_row()
        return GLib.SOURCE_REMOVE

    def load_visible_rows(self):
        if not self.rows or not self.get_mapped() or self._fast_scrolling:
            return
        vadj = self.scroller.get_vadjustment()
        page_size = vadj.get_page_size()
        if page_size <= 0:
            return
        view_top = vadj.get_value()
        view_bottom = view_top + page_size
        view_center = view_top + page_size * 0.5
        top = view_top - PREFETCH_MARGIN_PX
        bottom = view_bottom + PREFETCH_MARGIN_PX
        candidates = []
        for index, row in enumerate(self.rows):
            if row.requested or row.loaded:
                continue
            ok, bounds = row.compute_bounds(self.rows_box)
            if ok:
                row_top = bounds.get_y()
                row_bottom = row_top + bounds.get_height()
                if row_bottom >= top and row_top <= bottom:
                    row_center = row_top + bounds.get_height() * 0.5
                    candidates.append((abs(row_center - view_center), index, row))
            elif index < INITIAL_ROWS:
                candidates.append((0.0, index, row))
        candidates.sort(key=lambda entry: (entry[0], entry[1]))
        for _, _, row in candidates:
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
                self.sync_carousel(list(row.items) if row is not None else [])
        self.update_page()
        self._queue_visible_rows()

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
        task = asyncio.create_task(self._refresh_revalidated_row(row))
        if hasattr(task, "set_priority"):
            task.set_priority(GLib.PRIORITY_DEFAULT_IDLE)
        row.revalidate_task = task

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
        self.waiting_rows.append((row, metas))
        self._schedule_show_next_row()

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
            self._queue_visible_rows()
            return
        row.task = None
        row.loaded = True
        self.waiting_rows.append((row, metas))
        self._schedule_show_next_row()

    def _row_viewport_distance(self, row) -> float:
        vadj = self.scroller.get_vadjustment()
        view_center = vadj.get_value() + vadj.get_page_size() * 0.5
        ok, bounds = row.compute_bounds(self.rows_box)
        if not ok:
            return float("inf")
        return abs((bounds.get_y() + bounds.get_height() * 0.5) - view_center)

    def _schedule_show_next_row(self, delayed: bool = False):
        if not self.waiting_rows or self._show_row_source or self._scrolling or not self.get_mapped():
            return
        delay = ROW_SHOW_INTERVAL_MS if delayed else 0
        self._show_row_source = GLib.timeout_add(
            delay,
            self.show_next_row,
            priority=GLib.PRIORITY_DEFAULT_IDLE,
        )

    def show_next_row(self):
        self._show_row_source = 0
        if not self.waiting_rows or self._scrolling or not self.get_mapped():
            return GLib.SOURCE_REMOVE
        if len(self.waiting_rows) > 1:
            pick = min(
                range(len(self.waiting_rows)),
                key=lambda i: self._row_viewport_distance(self.waiting_rows[i][0]),
            )
            row, metas = self.waiting_rows.pop(pick)
        else:
            row, metas = self.waiting_rows.pop(0)
        if row in self.rows:
            row.set_items(metas[:ROW_LIMIT])
            if row.catalog.key == self.featured_key:
                new_featured = [meta for meta in metas if meta.description][:CAROUSEL_SIZE]
                current_ids = [
                    self.carousel.get_nth_page(i).model.id
                    for i in range(self.carousel.get_n_pages())
                ]
                if [meta.id for meta in new_featured] != current_ids:
                    self.sync_carousel(metas)
        if self.waiting_rows:
            self._schedule_show_next_row(delayed=True)
        else:
            self._update_culling()
            self.load_visible_rows()
        return GLib.SOURCE_REMOVE

    def on_see_all(self, row):
        Gio.Application.get_default().activate_action("show_catalog", GLib.Variant("s", row.catalog.key))
