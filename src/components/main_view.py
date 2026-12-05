from gi.repository import Adw, Gio, GObject, Gtk

from ..pages.addons import AddonsPage
from ..pages.discover import DiscoverPage
from ..pages.downloads import DownloadsPage
from ..pages.home import HomePage
from ..pages.library import LibraryPage
from ..pages.search import SearchPage


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/main_view.ui')
class ChelseaMainView(Adw.BreakpointBin):
    __gtype_name__ = 'ChelseaMainView'

    main_stack = Gtk.Template.Child()
    split_view = Gtk.Template.Child()
    main_nav_view = Gtk.Template.Child()
    toast_overlay = Gtk.Template.Child()
    discover_page = Gtk.Template.Child()
    search_page = Gtk.Template.Child()

    active_downloads = GObject.Property(type=int, default=0)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        app = Gio.Application.get_default()
        app.downloads.bind_property("active", self, "active-downloads", GObject.BindingFlags.SYNC_CREATE)
        self.main_stack.connect("notify::visible-child", self.on_page_changed)

    def on_page_changed(self, stack, pspec):
        if self.split_view.get_collapsed():
            self.split_view.set_show_sidebar(False)

    def show_tab(self, name: str):
        self.pop_to_main()
        self.main_stack.set_visible_child_name(name)

    def push_page(self, page: Adw.NavigationPage):
        self.main_nav_view.push(page)

    def pop_page(self):
        self.main_nav_view.pop()

    def pop_to_main(self):
        if self.main_nav_view.get_visible_page().get_tag() != "main":
            self.main_nav_view.pop_to_tag("main")

    def focus_search(self):
        self.search_page.focus_entry()

    def search_for(self, text: str):
        self.search_page.search_for(text)

    def select_catalog(self, key: str):
        self.discover_page.select_catalog(key)

    def show_toast(self, message: str):
        self.toast_overlay.dismiss_all()
        self.toast_overlay.add_toast(Adw.Toast(title=message, timeout=3, use_markup=False))

    def connect_page_popped(self, callback) -> int:
        return self.main_nav_view.connect("popped", callback)

    def disconnect_page_popped(self, handler_id: int):
        self.main_nav_view.disconnect(handler_id)
