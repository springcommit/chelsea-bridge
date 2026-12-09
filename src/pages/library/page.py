from gettext import gettext as _

from gi.repository import Adw, Gio, GObject, Gtk

from ...components import Grid
from ...components.dropdowns import make_shrinkable
from ...core.formats import type_title


def compare(first, second):
    return (first > second) - (first < second)


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/library/page.ui')
class LibraryPage(Adw.Bin):
    __gtype_name__ = "ChelseaLibraryPage"

    stack = Gtk.Template.Child()
    sign_in_button = Gtk.Template.Child()
    type_dropdown = Gtk.Template.Child()
    sort_dropdown = Gtk.Template.Child()
    grid = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        make_shrinkable(self.type_dropdown, self.sort_dropdown)
        app = Gio.Application.get_default()
        self.stremio = app.stremio
        self.types = [""]
        self._wanted_type = ""
        self._sort_key = 0
        self.filter = Gtk.CustomFilter.new(self.filter_func)
        self.sorter = Gtk.CustomSorter.new(self.sort_func)
        self.type_dropdown.set_model(Gtk.StringList.new([_("All")]))
        filtered = Gtk.FilterListModel(model=self.stremio.library, filter=self.filter)
        self.model = Gtk.SortListModel(model=filtered, sorter=self.sorter)
        self.grid.bind_model(self.model, get_meta=lambda item: item.meta)
        self.model.connect("items-changed", lambda *args: self.update_state())

        self.stremio.bind_property("signed-in", self.sign_in_button, "visible",
                                       GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.INVERT_BOOLEAN)
        self._dirty = True
        self.stremio.connect("notify::library-revision", lambda *args: self.on_library_revision())
        self.connect("map", self.on_map)

    def on_library_revision(self):
        if self.get_mapped():
            self._dirty = False
            self.on_library_changed()
        else:
            self._dirty = True

    def on_map(self, widget):
        if self._dirty:
            self._dirty = False
            self.on_library_changed()

    def on_library_changed(self):
        types = [""]
        for item in self.stremio.savedItems():
            if item.type not in types:
                types.append(item.type)
        if types != self.types:
            selected = self.types[self.type_dropdown.get_selected()] if self.types else ""
            self.types = types
            labels = [type_title(item) if item else _("All") for item in types]
            self.type_dropdown.set_model(Gtk.StringList.new(labels))
            self.type_dropdown.set_selected(types.index(selected) if selected in types else 0)
        self._sync_filter_key()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self._sync_sort_key()
        self.sorter.changed(Gtk.SorterChange.DIFFERENT)
        self.update_state()

    def _sync_filter_key(self):
        index = self.type_dropdown.get_selected()
        self._wanted_type = self.types[index] if 0 <= index < len(self.types) else ""

    def _sync_sort_key(self):
        self._sort_key = self.sort_dropdown.get_selected()

    def update_state(self):
        self.stack.set_visible_child_name("grid" if self.model.get_n_items() else "empty")

    def filter_func(self, item):
        if not item.in_library:
            return False
        return not self._wanted_type or item.type == self._wanted_type

    def sort_func(self, first, second, *args):
        key = self._sort_key
        if key == 0:
            return compare(second.last_watched or second.modified_at, first.last_watched or first.modified_at)
        if key == 1:
            return compare(second.added_at, first.added_at)
        return compare(first.name.lower(), second.name.lower())

    @Gtk.Template.Callback()
    def on_filter_changed(self, dropdown, pspec):
        self._sync_filter_key()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)

    @Gtk.Template.Callback()
    def on_sort_changed(self, dropdown, pspec):
        self._sync_sort_key()
        self.sorter.changed(Gtk.SorterChange.DIFFERENT)
