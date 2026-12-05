from gi.repository import Adw, Gtk

from .aspect_lock import AspectLock
from ..pages.profiles import ProfilesPage
from .main_view import ChelseaMainView


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/window.ui')
class ChelseaWindow(Adw.ApplicationWindow):
    __gtype_name__ = 'ChelseaWindow'

    main_bin = Gtk.Template.Child()
    window_stack = Gtk.Template.Child()
    window_toasts = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.aspect_lock = AspectLock(self)
        self.main_view = ChelseaMainView()
        self.main_bin.set_child(self.main_view)

    def is_main_visible(self) -> bool:
        return self.window_stack.get_visible_child_name() == "main"

    def show_profiles(self):
        self.main_view.pop_to_main()
        self.window_stack.set_visible_child_name("profiles")

    def show_main(self):
        self.window_stack.set_visible_child_name("main")

    def show_tab(self, name: str):
        self.main_view.show_tab(name)

    def push_page(self, page: Adw.NavigationPage):
        self.main_view.push_page(page)

    def pop_page(self):
        self.main_view.pop_page()

    def pop_to_main(self):
        self.main_view.pop_to_main()

    def focus_search(self):
        self.main_view.focus_search()

    def search_for(self, text: str):
        self.main_view.search_for(text)

    def select_catalog(self, key: str):
        self.main_view.select_catalog(key)

    def show_toast(self, message: str):
        if not self.is_main_visible():
            self.toast(message)
            return
        self.main_view.show_toast(message)

    def connect_page_popped(self, callback) -> int:
        return self.main_view.connect_page_popped(callback)

    def disconnect_page_popped(self, handler_id: int):
        self.main_view.disconnect_page_popped(handler_id)

    def toast(self, message: str):
        self.window_toasts.add_toast(Adw.Toast(title=message, timeout=4, use_markup=False))

    @Gtk.Template.Callback()
    def on_profile_chosen(self, page, profile):
        self.get_application().select_profile(profile)

    @Gtk.Template.Callback()
    def on_add_profile(self, page):
        self.get_application().activate_action("sign_in", None)
