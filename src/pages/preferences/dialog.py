import asyncio
from gettext import gettext as _

from gi.repository import Adw, Gio, GLib, Gtk

from ...core import profiles
from ...components.avatars import load_avatar
from ...components.download_location import choose_folder, folder_label
from ...components.language_row import setup_language_row
from ...core.gpu import nvidia_available
from .crop_dialog import CropDialog


PROFILES = ("soft", "balanced", "fast")
AUTOPLAY_MODES = ("manual", "first", "match")


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/preferences/dialog.ui')
class PreferencesDialog(Adw.PreferencesDialog):
    __gtype_name__ = "ChelseaPreferencesDialog"

    account_avatar = Gtk.Template.Child()
    name_row = Gtk.Template.Child()
    email_row = Gtk.Template.Child()
    sign_in_row = Gtk.Template.Child()
    sign_out_row = Gtk.Template.Child()
    hwdec_row = Gtk.Template.Child()
    discrete_gpu_row = Gtk.Template.Child()
    resize_window_row = Gtk.Template.Child()
    keep_aspect_row = Gtk.Template.Child()
    passthrough_row = Gtk.Template.Child()
    autoplay_row = Gtk.Template.Child()
    autoplay_pattern_row = Gtk.Template.Child()
    instant_resume_row = Gtk.Template.Child()
    skip_segments_row = Gtk.Template.Child()
    advisories_row = Gtk.Template.Child()
    download_folder_row = Gtk.Template.Child()
    jellyfin_group = Gtk.Template.Child()
    realtime_monitor_row = Gtk.Template.Child()
    audio_language_row = Gtk.Template.Child()
    subtitle_language_row = Gtk.Template.Child()
    hide_subtitles_row = Gtk.Template.Child()
    group_streams_row = Gtk.Template.Child()
    open_last_profile_row = Gtk.Template.Child()
    profile_row = Gtk.Template.Child()
    cache_row = Gtk.Template.Child()
    upload_row = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        app = Gio.Application.get_default()
        self.settings = app.settings
        self.stremio = app.stremio
        self.engine = app.engine

        self.settings.bind("hardware-decoding", self.hwdec_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("prefer-discrete-gpu", self.discrete_gpu_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.discrete_gpu_row.set_visible(nvidia_available())
        self.settings.bind("resize-window", self.resize_window_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("keep-aspect-ratio", self.keep_aspect_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.keep_aspect_row.set_visible(self.get_display().__gtype__.name == "GdkWaylandDisplay")
        self.settings.bind("audio-passthrough", self.passthrough_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("instant-resume", self.instant_resume_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("skip-segments", self.skip_segments_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("content-advisories", self.advisories_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.bind_choice(self.autoplay_row, "autoplay", AUTOPLAY_MODES)
        self.autoplay_pattern_row.set_text(self.settings.get_string("autoplay-pattern"))
        self.update_pattern_row()
        self.settings.bind("torrent-cache-size", self.cache_row, "value", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("torrent-upload", self.upload_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.download_folder_row.set_subtitle(folder_label(self.settings))
        self.settings.bind("jellyfin-realtime-monitor", self.realtime_monitor_row, "active",
                           Gio.SettingsBindFlags.DEFAULT)
        self.jellyfin_group.set_visible(app.jellyfin.available)
        setup_language_row(self.audio_language_row, self.settings, "audio-language")
        setup_language_row(self.subtitle_language_row, self.settings, "subtitle-language")
        self.settings.bind("hide-other-subtitles", self.hide_subtitles_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("group-streams", self.group_streams_row, "active", Gio.SettingsBindFlags.DEFAULT)
        self.settings.bind("open-last-profile", self.open_last_profile_row, "active", Gio.SettingsBindFlags.DEFAULT)

        profile = self.settings.get_string("torrent-profile")
        self.profile_row.set_selected(PROFILES.index(profile) if profile in PROFILES else 1)
        self.profile_row.connect("notify::selected", self.on_profile_changed)

        self.add_picture_actions()
        self.account_handler = self.stremio.connect("notify::signed-in", lambda *args: self.update_account())
        self.connect("closed", lambda *args: self.stremio.disconnect(self.account_handler))
        self.update_account()

    def update_account(self):
        profile = self.stremio.profile or {}
        is_account = profile.get("kind") == profiles.ACCOUNT
        self.name_row.set_text(profile.get("name", ""))
        self.email_row.set_subtitle(profile.get("email", ""))
        self.email_row.set_visible(is_account)
        self.account_avatar.set_text(profile.get("name", ""))
        load_avatar(self.account_avatar, profiles.picture_url(profile, self.stremio.avatar_url))
        self.remove_picture_action.set_enabled(bool(profile.get("picture")))
        self.sign_in_row.set_visible(not is_account)
        self.sign_out_row.set_visible(is_account)

    def add_picture_actions(self):
        group = Gio.SimpleActionGroup()
        choose = Gio.SimpleAction.new("choose-picture", None)
        choose.connect("activate", lambda action, value: self.choose_picture())
        group.add_action(choose)
        self.remove_picture_action = Gio.SimpleAction.new("remove-picture", None)
        self.remove_picture_action.connect("activate", lambda action, value: self.set_picture(""))
        group.add_action(self.remove_picture_action)
        self.insert_action_group("account", group)

    def choose_picture(self):
        images = Gtk.FileFilter(name=_("Images"))
        images.add_mime_type("image/*")
        filters = Gio.ListStore(item_type=Gtk.FileFilter)
        filters.append(images)
        dialog = Gtk.FileDialog(title=_("Choose Picture"), filters=filters)
        dialog.open(self.get_root(), None, self.on_picture_chosen)

    def on_picture_chosen(self, dialog, result):
        try:
            chosen = dialog.open_finish(result)
        except GLib.Error:
            return
        folder = profiles.pictures_folder()
        folder.mkdir(parents=True, exist_ok=True)
        saved = folder / f"{self.stremio.profile['id']}.png"
        try:
            crop = CropDialog(chosen.get_path(), str(saved))
        except GLib.Error as error:
            self.add_toast(Adw.Toast(title=_("Could not open this picture")))
            print(f"preferences: could not open picture: {error.message}")
            return
        crop.connect("cropped", lambda dialog: self.set_picture(saved.as_uri()))
        crop.present(self)

    def set_picture(self, uri: str):
        profile = self.stremio.profile
        if profile is None:
            return
        profiles.update_profile(self.settings, profile["id"], picture=uri)
        profile["picture"] = uri
        self.update_account()

    def bind_choice(self, row, key: str, choices: tuple):
        value = self.settings.get_string(key)
        row.set_selected(choices.index(value) if value in choices else 0)
        row.connect("notify::selected", lambda row, pspec: self.on_choice_changed(row, key, choices))

    def on_choice_changed(self, row, key: str, choices: tuple):
        self.settings.set_string(key, choices[row.get_selected()])
        self.update_pattern_row()

    def update_pattern_row(self):
        self.autoplay_pattern_row.set_visible(self.settings.get_string("autoplay") == "match")

    @Gtk.Template.Callback()
    def on_pattern_applied(self, row):
        self.settings.set_string("autoplay-pattern", row.get_text().strip())

    def on_profile_changed(self, row, pspec):
        self.settings.set_string("torrent-profile", PROFILES[row.get_selected()])

    @Gtk.Template.Callback()
    def on_sign_in_activated(self, button):
        from ..setup import SetupDialog
        SetupDialog(login_only=True).present(self)

    @Gtk.Template.Callback()
    def on_sign_out_activated(self, button):
        asyncio.create_task(self.sign_out())

    async def sign_out(self):
        app = Gio.Application.get_default()
        profile = self.stremio.profile
        await self.stremio.logOut()
        profiles.remove_profile(self.settings, app.secrets, profile["id"])
        self.close()
        app.activate_action("switch_profile", None)

    @Gtk.Template.Callback()
    def on_name_applied(self, row):
        name = row.get_text().strip()
        profile = self.stremio.profile
        if not name or profile is None:
            row.set_text(profile.get("name", "") if profile else "")
            return
        profiles.update_profile(self.settings, profile["id"], name=name)
        profile["name"] = name
        self.account_avatar.set_text(name)

    @Gtk.Template.Callback()
    def on_download_folder_activated(self, row):
        choose_folder(self.get_root(), self.settings, row)

    @Gtk.Template.Callback()
    def on_scan_library_activated(self, row):
        app = Gio.Application.get_default()
        app.jellyfin.runInBackground(app.jellyfin.add_downloads(app.downloads.folder()))
        self.add_toast(Adw.Toast(title=_("Scanning the download location")))

    @Gtk.Template.Callback()
    def on_clear_cache_activated(self, row):
        if self.engine.available:
            self.engine.reclaimDiskCache(0)
        self.add_toast(Adw.Toast(title=_("Torrent cache cleared")))
