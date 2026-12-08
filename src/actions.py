import asyncio
from gettext import gettext as _

from gi.repository import Adw, GLib, Gtk

from .integrations import IntegrationError


def get_window(app):
    return app.get_active_window() or app.window


def switch_page(app, name: str):
    get_window(app).show_tab(name)


def open_home_page(app):
    switch_page(app, 'home')


def open_discover_page(app):
    switch_page(app, 'discover')


def open_library_page(app):
    switch_page(app, 'library')


def open_downloads_page(app):
    switch_page(app, 'downloads')


def open_addons_page(app):
    switch_page(app, 'addons')


def open_search_page(app):
    switch_page(app, 'search')
    get_window(app).focus_search()


def search_for(app, text: str):
    switch_page(app, 'search')
    get_window(app).search_for(text)


def show_catalog(app, key: str):
    switch_page(app, 'discover')
    get_window(app).select_catalog(key)


def show_page(app, page: Adw.NavigationPage):
    get_window(app).push_page(page)


def show_dialog(app, dialog: Adw.Dialog):
    window = get_window(app)
    parent = window.get_visible_dialog() if hasattr(window, "get_visible_dialog") else None
    dialog.present(parent or window)


def show_toast(app, message: str):
    get_window(app).show_toast(message)


def open_uri(app, uri: str):
    Gtk.UriLauncher.new(uri).launch(get_window(app), None, None)


def open_link(app, uri: str):
    target = app.media.parse_link(uri)
    if target is None:
        show_toast(app, _("Chelsea can't open this link"))
        return None
    page = target["page"]
    if page == "details":
        return show_meta(app, target["type"], target["id"])
    if page == "addon":
        from .components.link_dialog import LinkDialog
        from .components.links import Link
        show_dialog(app, LinkDialog(Link("addon", target["url"])))
    elif page == "search":
        switch_page(app, "search")
        get_window(app).search_for(target["query"])
    else:
        switch_page(app, page)
    return None


def switch_profile(app):
    get_window(app).show_profiles()


def sign_in(app, email: str = ""):
    from .pages.setup import SetupDialog
    show_dialog(app, SetupDialog(login_only=True, email=email))


async def play_meta(app, meta_type: str, meta_id: str):
    await show_meta(app, meta_type, meta_id, play=True)


async def show_meta(app, meta_type: str, meta_id: str, play: bool = False):
    from .pages.details import DetailsPage
    integration = app.media.for_meta(meta_id)
    meta = integration.getModel('Meta', (meta_type, meta_id))
    if meta is None:
        try:
            meta = await integration.getMeta(meta_type, meta_id)
        except IntegrationError as error:
            show_toast(app, str(error))
            return
    show_page(app, DetailsPage(meta, play=play))


def register_action(app, callback, shortcuts: list | None = None, parameter_type: str = "s"):
    shortcuts = shortcuts or []

    def call_action(action, variant):
        if variant is None:
            result = callback(app)
        else:
            value = variant.unpack()
            result = callback(app, *value) if isinstance(value, tuple) else callback(app, value)
        if asyncio.iscoroutine(result):
            task = asyncio.create_task(result)
            task.add_done_callback(
                lambda t: not t.cancelled() and t.exception()
                and print(f"Action '{callback.__name__}' failed:", t.exception())
            )

    app.create_action(
        name=callback.__name__,
        callback=call_action,
        shortcuts=shortcuts,
        parameter_type=GLib.VariantType.new(parameter_type) if parameter_type else None,
    )


def register_actions(app):
    register_action(app, show_meta, parameter_type="(ss)")
    register_action(app, play_meta, parameter_type="(ss)")
    register_action(app, show_catalog)
    register_action(app, search_for)
    register_action(app, switch_page)
    register_action(app, show_toast)
    register_action(app, open_uri)
    register_action(app, open_link)
    register_action(app, open_search_page, ['<control>f', '<control>k', '<alt>2'], parameter_type=None)
    register_action(app, open_home_page, ['<alt>1'], parameter_type=None)
    register_action(app, open_discover_page, ['<alt>4'], parameter_type=None)
    register_action(app, open_library_page, ['<control>l', '<alt>3'], parameter_type=None)
    register_action(app, open_addons_page, ['<alt>6'], parameter_type=None)
    register_action(app, open_downloads_page, ['<alt>5'], parameter_type=None)
    register_action(app, sign_in, parameter_type=None)
    register_action(app, switch_profile, parameter_type=None)
