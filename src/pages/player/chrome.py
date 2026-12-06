from gettext import gettext as _

from gi.repository import Gdk, GLib

HIDE_UI_S = 2
INDICATOR_MS = 385
PAUSE_SCREEN_S = 5


class PlayerChromeController:

    def __init__(self, page, controls_box, headerbar, controls_separator,
                 revealer_ui, revealer_icon_indicator, icon_indicator,
                 status_stack, status_label, status_detail, error_label, error_detail,
                 pause_screen, pause_title, pause_episode_info, pause_episode_title,
                 pause_description, menu_buttons: tuple,
                 is_paused, is_click_holding, get_duration, get_status_detail,
                 on_hide_overlays, on_set_cursor, is_fullscreen, has_visible_dialog):
        self.controls_box = controls_box
        self.headerbar = headerbar
        self.controls_separator = controls_separator
        self.revealer_ui = revealer_ui
        self.revealer_icon_indicator = revealer_icon_indicator
        self.icon_indicator = icon_indicator
        self.status_stack = status_stack
        self.status_label = status_label
        self.status_detail = status_detail
        self.error_label = error_label
        self.error_detail = error_detail
        self.pause_screen = pause_screen
        self.pause_title = pause_title
        self.pause_episode_info = pause_episode_info
        self.pause_episode_title = pause_episode_title
        self.pause_description = pause_description
        self.menu_buttons = menu_buttons

        self.is_paused = is_paused
        self.is_click_holding = is_click_holding
        self.get_duration = get_duration
        self.get_status_detail = get_status_detail
        self.on_hide_overlays = on_hide_overlays
        self.on_set_cursor = on_set_cursor
        self.is_fullscreen = is_fullscreen
        self.has_visible_dialog = has_visible_dialog

        self.opening = True
        self.failed = False
        self.waiting_for_cache = False
        self.cache_percent = None
        self.pause_ready = False
        self.last_motion = None
        self.hide_source = 0
        self.pause_source = 0
        self.indicator_source = 0

        from gi.repository import Gtk

        self.motion_controls = Gtk.EventControllerMotion()
        self.controls_box.add_controller(self.motion_controls)
        self.motion_header = Gtk.EventControllerMotion()
        self.headerbar.add_controller(self.motion_header)
        self.motion_separator = Gtk.EventControllerMotion()
        self.controls_separator.add_controller(self.motion_separator)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self.on_motion)
        page.add_controller(motion)

        for button in self.menu_buttons:
            button.connect("notify::active", self.on_menu_active_changed)

    def set_status(self, title: str):
        self.failed = False
        self.opening = True
        self.cache_percent = None
        self.status_label.set_label(title)
        self.update_status()

    def set_error(self, title: str, detail: str):
        self.failed = True
        self.error_label.set_label(title)
        self.error_detail.set_label(detail)
        self.error_detail.set_visible(bool(detail))
        self.update_status()
        self.show_ui(stay=True)

    def set_buffering(self, waiting: bool):
        self.waiting_for_cache = waiting
        if waiting:
            self.status_label.set_label(_("Buffering"))
        self.update_status()

    def set_cache_percent(self, value):
        self.cache_percent = value
        if self.status_stack.get_visible():
            self.update_status()

    def mark_opened(self):
        self.opening = False
        self.update_status()

    def update_status(self):
        if self.failed:
            self.status_stack.set_visible_child_name("error")
            self.status_stack.set_visible(True)
            return
        loading = self.opening or self.waiting_for_cache
        self.status_stack.set_visible_child_name("loading")
        self.status_stack.set_visible(loading)
        if loading:
            detail = self.get_status_detail(self.cache_percent)
            self.status_detail.set_label(detail)
            self.status_detail.set_visible(bool(detail))

    def show_icon_indicator(self, icon: str):
        if self.opening:
            return
        if self.indicator_source:
            GLib.source_remove(self.indicator_source)
            self.indicator_source = 0
        self.icon_indicator.set_from_icon_name(icon)
        self.revealer_icon_indicator.set_reveal_child(True)
        self.indicator_source = GLib.timeout_add(INDICATOR_MS, self.hide_icon_indicator)

    def hide_icon_indicator(self):
        self.indicator_source = 0
        self.revealer_icon_indicator.set_reveal_child(False)
        return GLib.SOURCE_REMOVE

    def show_ui(self, stay: bool = False):
        self.on_set_cursor(None)
        self.revealer_ui.set_reveal_child(True)
        self.update_pause_screen()
        if stay:
            self.cancel_hide()
        else:
            self.hide_ui_timeout()

    def cancel_hide(self):
        if self.hide_source:
            GLib.source_remove(self.hide_source)
            self.hide_source = 0

    def hide_ui_timeout(self, seconds: int = HIDE_UI_S):
        self.cancel_hide()
        self.hide_source = GLib.timeout_add_seconds(seconds, self.hide_ui)

    def hide_ui(self):
        self.hide_source = 0
        active_or_hover = (
            (self.is_paused() and not self.pause_ready)
            or self.failed
            or self.motion_controls.props.contains_pointer
            or self.motion_header.props.contains_pointer
            or any(button.get_active() for button in self.menu_buttons)
        )
        if active_or_hover:
            return GLib.SOURCE_REMOVE
        self.revealer_ui.set_reveal_child(False)
        self.on_hide_overlays()
        self.update_pause_screen()
        if self.is_fullscreen() and not self.has_visible_dialog():
            self.on_set_cursor(Gdk.Cursor.new_from_name("none"))
        return GLib.SOURCE_REMOVE

    def on_menu_active_changed(self, button, pspec):
        self.update_pause_screen()
        if not button.get_active():
            self.hide_ui_timeout()

    def is_hovering_ui(self) -> bool:
        hovering = self.motion_controls.props.contains_pointer or self.motion_header.props.contains_pointer
        return hovering and not self.motion_separator.props.contains_pointer

    def on_motion(self, controller, x, y):
        position = (round(x), round(y))
        if self.last_motion != position and not self.is_click_holding():
            self.last_motion = position
            self.show_ui(stay=self.is_paused() and not self.pause_ready)

    def restart_pause_screen(self, meta, video):
        self.pause_ready = False
        if self.pause_source:
            GLib.source_remove(self.pause_source)
            self.pause_source = 0
        if self.is_paused() and not self.opening and not self.failed and self.get_duration() > 0:
            self.pause_source = GLib.timeout_add_seconds(
                PAUSE_SCREEN_S, lambda: self.on_pause_screen_ready(meta, video))
        self.update_pause_screen()

    def on_pause_screen_ready(self, meta, video):
        self.pause_source = 0
        self.pause_ready = True
        self.fill_pause_screen(meta, video)
        self.hide_ui()
        return GLib.SOURCE_REMOVE

    def fill_pause_screen(self, meta, video):
        self.pause_title.set_label(meta.name)
        self.pause_title.set_visible(meta.logo_paintable is None)
        has_episode = video is not None and (video.season or video.episode)
        if has_episode:
            self.pause_episode_info.set_label(_("S{season} E{episode}").format(
                season=video.season, episode=video.episode))
        self.pause_episode_info.set_visible(bool(has_episode))
        episode_title = video.title if video is not None else ""
        self.pause_episode_title.set_label(episode_title)
        self.pause_episode_title.set_visible(bool(episode_title))
        description = (video.overview if video is not None else "") or meta.description
        self.pause_description.set_label(description)
        self.pause_description.set_visible(bool(description))

    def update_pause_screen(self):
        visible = (
            self.pause_ready
            and not self.revealer_ui.get_reveal_child()
            and not self.opening
            and not any(button.get_active() for button in self.menu_buttons)
        )
        self.pause_screen.set_reveal_child(visible)

    def close(self):
        for name in ("hide_source", "pause_source", "indicator_source"):
            source = getattr(self, name)
            if source:
                GLib.source_remove(source)
                setattr(self, name, 0)
