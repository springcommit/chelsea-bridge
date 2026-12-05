from gettext import gettext as _
from pathlib import Path

from gi.repository import Adw, Gio, Gtk

from ... import player_launcher
from .download_row import DownloadRow


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/downloads/downloading.ui')
class DownloadingPage(Adw.Bin):
    __gtype_name__ = "ChelseaDownloadingPage"

    stack = Gtk.Template.Child()
    list = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        app = Gio.Application.get_default()
        self.downloads = app.downloads
        self.images = app.images
        self.sections = [
            (_("Downloading"), self.downloads.store),
            (_("Finished"), self.downloads.finished),
        ]
        stores = Gio.ListStore(item_type=Gio.ListModel)
        for title, store in self.sections:
            stores.append(store)
        self.model = Gtk.FlattenListModel(model=stores)
        self.model.connect("items-changed", lambda *args: self.update_page())
        self.list.set_model(Gtk.NoSelection(model=self.model))
        self.update_page()

    def update_page(self):
        self.stack.set_visible_child_name("list" if self.model.get_n_items() else "empty")

    def section_title(self, position: int) -> str:
        for title, store in self.sections:
            count = store.get_n_items()
            if position < count:
                return title
            position -= count
        return ""

    def play(self, item):
        player_launcher.play_local(Gio.Application.get_default(), item.path, item.title)

    @Gtk.Template.Callback()
    def on_activate(self, listview, position):
        item = self.model.get_item(position)
        if item.state == "done" and Path(item.path).exists():
            self.play(item)
        elif item.state in ("paused", "failed"):
            self.downloads.start(item)

    @Gtk.Template.Callback()
    def on_setup(self, factory, list_item):
        list_item.set_child(DownloadRow())

    @Gtk.Template.Callback()
    def on_bind(self, factory, list_item):
        row = list_item.get_child()
        row.model = list_item.get_item()
        row.task = self.images.startThumbnail(row.model, "poster")

    @Gtk.Template.Callback()
    def on_unbind(self, factory, list_item):
        row = list_item.get_child()
        self.images.stopThumbnail(row.model, row.task)
        row.model = None

    @Gtk.Template.Callback()
    def on_header_setup(self, factory, header):
        header.set_child(Gtk.Label(xalign=0, css_classes=["title-4"],
                                   margin_top=18, margin_bottom=6, margin_start=6))

    @Gtk.Template.Callback()
    def on_header_bind(self, factory, header):
        header.get_child().set_label(self.section_title(header.get_start()))
