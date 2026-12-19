from gi.repository import Gio, GObject, Gtk

from ..integrations import models
from .cards import open_meta, card_factory, same

INITIAL_CARDS = 8
CARD_CHUNK = 6
APPROX_CARD_WIDTH = 190
HSCROLL_PREFETCH_PX = 600


def _single_removed_index(old: list, new: list) -> int | None:
    if len(new) != len(old) - 1:
        return None
    for index, item in enumerate(old):
        if index == len(new) or item != new[index]:
            return index if old[index + 1:] == new[index:] else None
    return None


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/row.ui')
class Row(Gtk.Box):
    __gtype_name__ = "ChelseaRow"

    title = GObject.Property(type=str, default="")
    show_all = GObject.Property(type=bool, default=False)

    stack = Gtk.Template.Child()
    scroller = Gtk.Template.Child()
    list = Gtk.Template.Child()
    empty_label = Gtk.Template.Child()

    __gsignals__ = {
        "see-all": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        title: str = "",
        get_meta=same,
        item_type=models.Meta,
        on_remove=None,
        remove_tooltip: str = "",
        **kwargs,
    ):
        super().__init__(title=title, **kwargs)
        self.get_meta = get_meta
        self._all_items = []
        self.store = Gio.ListStore(item_type=item_type)
        self.list.set_model(Gtk.NoSelection(model=self.store))
        self.list.set_factory(card_factory(get_meta, on_remove=on_remove, remove_tooltip=remove_tooltip))
        self.task = None
        hadj = self.scroller.get_hadjustment()
        hadj.connect("value-changed", lambda *args: self._maybe_load_more())
        hadj.connect("notify::page-size", lambda *args: self._maybe_load_more())
        self.connect("map", lambda *args: self._maybe_load_more())

    @property
    def items(self) -> list:
        return self._all_items

    def _target_visible_cards(self) -> int:
        width = max(self.get_width(), int(self.scroller.get_hadjustment().get_page_size()))
        if width <= 0:
            return INITIAL_CARDS
        return max(INITIAL_CARDS, (width // APPROX_CARD_WIDTH) + 2)

    def _maybe_load_more(self):
        loaded = self.store.get_n_items()
        total = len(self._all_items)
        if loaded >= total:
            return
        hadj = self.scroller.get_hadjustment()
        page_size = hadj.get_page_size()
        needed = self._target_visible_cards()
        if page_size > 0 and (hadj.get_value() > 0 or hadj.get_upper() <= page_size):
            if hadj.get_value() + page_size + HSCROLL_PREFETCH_PX >= hadj.get_upper():
                needed = max(needed, loaded + CARD_CHUNK)
        if needed <= loaded:
            return
        end = min(total, needed)
        self.store.splice(loaded, 0, self._all_items[loaded:end])

    def set_placeholder(self):
        self.stack.set_visible_child_name("placeholder")

    def set_loading(self):
        self.stack.set_visible_child_name("loading")

    def set_items(self, items: list):
        if len(items) != len(self._all_items) or any(
            existing != item for existing, item in zip(self._all_items, items)
        ):
            removed_index = _single_removed_index(self._all_items, items)
            self._all_items = list(items)
            if removed_index is not None:
                if removed_index < self.store.get_n_items():
                    self.store.remove(removed_index)
                self._maybe_load_more()
            else:
                initial = min(len(self._all_items), self._target_visible_cards())
                self.store.splice(0, self.store.get_n_items(), self._all_items[:initial])
        self.stack.set_visible_child_name("items" if items else "empty")
        self.set_visible(bool(items))

    def set_error(self, message: str):
        self.empty_label.set_label(message)
        self.set_visible(False)

    @Gtk.Template.Callback()
    def on_see_all_clicked(self, button):
        self.emit("see-all")

    @Gtk.Template.Callback()
    def on_activate(self, view, position):
        open_meta(self.get_meta(self.store.get_item(position)))
