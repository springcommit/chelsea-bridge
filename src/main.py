import asyncio
import faulthandler
import os
import platform
import sys
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.events import GLibEventLoopPolicy

asyncio.set_event_loop_policy(GLibEventLoopPolicy())

from gettext import gettext as _

from gi.repository import Adw, Gio, GLib, Gtk

from . import actions, player_launcher
from .core import profiles
from .core.constants import APPLICATION_ID, DONATE_URL, NAME, RESOURCE_PATH, WEBSITE
from .core.http import close_shared_client
from .downloads import Downloads
from .core.gpu import prefer_nvidia_gpu
from .integrations import Images, Jellyfin, LoginFailed, MediaHub, Nuvio, Stremio
from .core.media_paths import has_videos
from .mpris import MPRIS
from .passwords import Secrets
from .playback_memory import PlaybackMemory

METAINFO_PATH = f'{RESOURCE_PATH}/{APPLICATION_ID}.metainfo.xml'
REFRESH_INTERVAL = 120
REFRESH_MIN_GAP = 30


class ChelseaApplication(Adw.Application):

    def __init__(self, version: str) -> None:
        super().__init__(application_id=APPLICATION_ID,
                         flags=Gio.ApplicationFlags.HANDLES_OPEN,
                         resource_base_path=RESOURCE_PATH)
        self.version = version
        self.settings = Gio.Settings(schema_id=APPLICATION_ID)
        self.images = Images()
        self.secrets = Secrets('stremio')
        self.stremio = Stremio(self.secrets)
        self.engine = Nuvio()
        self.window = None
        self.player_page = None
        self.pending_link = ''
        self.last_refresh = 0.0
        self.refresh_source = 0
        self.downloads = Downloads(self.settings, self.engine, self.start_engine)
        self.downloads.connect('finished', self.on_download_finished)
        self.jellyfin = Jellyfin(self.settings)
        self.media = MediaHub(self.stremio, [self.jellyfin])
        self.playback_memory = PlaybackMemory()
        self.settings.connect('changed::download-folder', self.on_download_folder_changed)
        self.settings.connect('changed::jellyfin-realtime-monitor', self.on_realtime_monitor_changed)
        self.mpris = MPRIS(raise_window=self.raise_window, quit_app=self.quit)

        self.create_action('quit', lambda *args: self.quit(), ['<control>q'])
        self.create_action('preferences', self.on_preferences_action, ['<control>comma'])
        self.create_action('shortcuts', self.on_shortcuts_action,
                           ['<control>question', '<control>slash'])
        self.create_action('about', self.on_about_action)
        self.create_action('donate', self.on_donate_action)
        actions.register_actions(self)

    def select_profile(self, profile: dict) -> None:
        self.settings.set_string('last-profile', profile['id'])
        self.media.use_profile(profile)
        self.last_refresh = time.monotonic()
        if self.window is not None:
            self.window.show_main()
        asyncio.create_task(self.start_integration(profile))
        asyncio.create_task(self.start_jellyfin_profile())
        self.remind_to_donate()

    async def start_integration(self, profile: dict) -> None:
        try:
            await self.stremio.start()
        except LoginFailed as error:
            if self.window is not None:
                self.window.show_profiles()
                self.window.toast(str(error))
                actions.sign_in(self, email=profile.get('email', ''))
        except Exception as error:
            print(f'[chelsea] starting {self.stremio.display_name} failed: {error}')
            self.stremio.ready = True
        self.open_pending_link()

    async def start_jellyfin_profile(self) -> None:
        try:
            await self.jellyfin.start()
        except Exception as error:
            print(f'[chelsea] loading downloads from jellyfin failed: {error}')
            self.jellyfin.ready = True

    def add_account(self, email: str, auth_key: str, user: dict) -> dict:
        self.secrets.save(email, auth_key)
        user = user or {}
        return profiles.add_account(self.settings, email, user.get('fullname') or '', user.get('avatar') or '')


    def watch_window(self, window):
        window.connect('notify::is-active', self.on_window_active)
        if not self.refresh_source:
            self.refresh_source = GLib.timeout_add_seconds(REFRESH_INTERVAL, self.on_refresh_tick)

    def on_window_active(self, window, pspec):
        if window.is_active():
            self.refresh_soon()

    def on_refresh_tick(self):
        if self.window is not None and self.window.is_active():
            self.refresh_soon()
        return GLib.SOURCE_CONTINUE

    def refresh_soon(self):
        now = time.monotonic()
        if not self.stremio.ready or now - self.last_refresh < REFRESH_MIN_GAP:
            return
        self.last_refresh = now
        self.media.refresh_ready()

    def start_engine(self) -> bool:
        if self.engine.available:
            return True
        return self.engine.start(
            profile=self.settings.get_string('torrent-profile'),
            disk_cache_bytes=self.settings.get_int('torrent-cache-size') * 1024 ** 3,
            upload=self.settings.get_boolean('torrent-upload'),
        )

    async def start_jellyfin(self) -> None:
        try:
            await self.jellyfin.start_instance(self.downloads.folder())
        except Exception as error:
            print(f'[chelsea] starting jellyfin failed: {error}')

    async def start_jellyfin_if_needed(self) -> None:
        if self.jellyfin.serverRunning:
            return
        if await asyncio.to_thread(has_videos, self.downloads.folder()):
            await self.start_jellyfin()

    def on_download_finished(self, downloads, item) -> None:
        self.jellyfin.runInBackground(self.jellyfin.add_downloads(self.downloads.folder()))

    def on_download_folder_changed(self, settings, key) -> None:
        folder = self.downloads.folder()
        if self.jellyfin.serverRunning:
            self.jellyfin.runInBackground(self.jellyfin.add_libraries(folder))
        else:
            asyncio.create_task(self.start_jellyfin_if_needed())

    def on_realtime_monitor_changed(self, settings, key) -> None:
        if self.jellyfin.serverRunning:
            self.jellyfin.runInBackground(self.jellyfin.update_library_options())

    def do_activate(self) -> None:
        if self.window is not None:
            self.window.present()
            return
        asyncio.create_task(self.start_jellyfin_if_needed())
        window = self.open_window()
        if not self.settings.get_boolean('welcome-shown'):
            window.show_profiles()
            from .pages.setup import SetupDialog
            SetupDialog().present(window)
            return
        last_profile = profiles.find_profile(self.settings, self.settings.get_string('last-profile'))
        if self.settings.get_boolean('open-last-profile') and last_profile is not None:
            self.select_profile(last_profile)
        else:
            window.show_profiles()

    def do_open(self, files, n_files, hint) -> None:
        self.do_activate()
        for file in files:
            self.pending_link = file.get_uri()
        self.open_pending_link()

    def open_pending_link(self) -> None:
        if not self.pending_link or self.window is None:
            return
        if not self.window.is_main_visible() or not self.stremio.ready:
            return
        link, self.pending_link = self.pending_link, ''
        self.activate_action('open_link', GLib.Variant('s', link))

    def open_window(self):
        from .window import ChelseaWindow
        if self.window is None:
            self.window = ChelseaWindow(application=self)
            self.window.connect('close-request', self.on_window_closed)
            self.watch_window(self.window)
        self.window.present()
        return self.window

    def on_window_closed(self, window) -> bool:
        if self.refresh_source:
            GLib.source_remove(self.refresh_source)
            self.refresh_source = 0
        self.window = None
        return False

    def raise_window(self) -> None:
        window = self.get_active_window() or self.window
        if window is not None:
            window.present()

    def play_stream(self, meta, video, video_id: str, stream, from_start: bool = False) -> None:
        player_launcher.play_stream(self, meta, video, video_id, stream, from_start=from_start)

    def play_local(self, path: str, title: str) -> None:
        player_launcher.play_local(self, path, title)

    def open_link_dialog(self, link) -> None:
        player_launcher.open_link_dialog(self, link)

    def do_shutdown(self) -> None:
        if self.refresh_source:
            GLib.source_remove(self.refresh_source)
            self.refresh_source = 0
        if self.player_page is not None:
            self.player_page.close_player()
        self.mpris.close()
        self.media.close()
        self.images.close()
        self.downloads.close()
        self.playback_memory.flush()
        close_shared_client()
        self.jellyfin.terminate_instance()
        self.engine.stop()
        Adw.Application.do_shutdown(self)

    def debug_info(self) -> str:
        lines = [
            f'{NAME}: {self.version}',
            f'Jellyfin: {"running" if self.jellyfin.serverRunning else "not running"}',
            f'Signed in: {"yes" if self.stremio.signed_in else "no"}',
            f'Addons: {", ".join(addon.name for addon in self.stremio.addons)}',
            f'Nuvio engine: {self.engine.version() or "not started"}',
            f'Platform: {platform.platform()}',
            f'Python: {platform.python_version()}',
            f'GTK: {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}',
            f'Libadwaita: {Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}',
        ]
        if os.path.exists('/.flatpak-info'):
            lines.append('Flatpak: yes')
        return '\n'.join(lines)

    def on_about_action(self, *args) -> None:
        dialog = Adw.AboutDialog.new_from_appdata(METAINFO_PATH, self.version)
        dialog.set_version(self.version)
        dialog.set_developer_name('Riyan Parvez')
        dialog.set_website(WEBSITE)
        dialog.set_issue_url(f'{WEBSITE}/issues')
        dialog.set_developers([f'Riyan Parvez {WEBSITE}'])
        dialog.set_designers([f'Riyan Parvez {WEBSITE}'])
        dialog.set_translator_credits(_('translator-credits'))
        dialog.set_copyright('© 2026 Riyan Parvez')
        dialog.set_debug_info(self.debug_info())
        dialog.set_debug_info_filename('chelsea-debug-info.txt')
        dialog.add_link(_('Buy Me a Coffee'), DONATE_URL)
        dialog.add_other_app('io.github.riyaniii.Kaori', 'Kaori', _('Read and discover comics.'))
        dialog.add_acknowledgement_section(_('Built With'), [
            'Stremio https://www.stremio.com',
            'Nuvio Engine https://github.com/NuvioMedia/nuvio-engine',
            'mpv https://mpv.io',
            'Jellyfin https://jellyfin.org',
            'FFmpeg https://ffmpeg.org',
            'IntroDB https://introdb.app',
            'Cine https://github.com/diegopvlk/Cine',
            'Showtime https://apps.gnome.org/Showtime',
            'GTK https://gtk.org',
            'Libadwaita https://gnome.pages.gitlab.gnome.org/libadwaita/',
            'Blueprint https://gnome.pages.gitlab.gnome.org/blueprint-compiler/',
        ])
        dialog.add_legal_section('Nuvio Engine', '© Nuvio contributors', Gtk.License.GPL_3_0, None)
        dialog.add_legal_section('Cine', '© Diego Povliuk. The player design is based on Cine.',
                                 Gtk.License.GPL_3_0, None)
        dialog.add_legal_section('mpv', '© mpv contributors', Gtk.License.LGPL_2_1, None)
        dialog.add_legal_section('Jellyfin', '© Jellyfin contributors', Gtk.License.GPL_2_0, None)
        dialog.add_legal_section('FFmpeg', '© FFmpeg contributors', Gtk.License.GPL_2_0, None)
        dialog.add_legal_section(
            _('Icons'),
            _('Some icons come from the GNOME Icon Development Kit'),
            Gtk.License.CUSTOM,
            _('These icons are dedicated to the public domain (CC0 1.0).'),
        )
        dialog.present(self.props.active_window)

    def on_donate_action(self, *args) -> None:
        from .components.donate import DonateDialog
        if self.window:
            DonateDialog().present(self.window)

    def remind_to_donate(self) -> None:
        from .components.donate import reminder_due
        if self.settings.get_boolean('welcome-shown') and reminder_due(self.settings):
            GLib.timeout_add_seconds(3, self.show_donate_reminder)

    def show_donate_reminder(self) -> bool:
        if self.window and self.window.get_visible_dialog() is None:
            self.on_donate_action()
        return GLib.SOURCE_REMOVE

    def on_preferences_action(self, *args) -> None:
        from .pages.preferences import PreferencesDialog
        if self.window:
            PreferencesDialog().present(self.window)

    def on_shortcuts_action(self, *args) -> None:
        from .components import build_shortcuts
        build_shortcuts().present(self.props.active_window)

    def create_action(self, name, callback, shortcuts=None, parameter_type=None) -> None:
        action = Gio.SimpleAction.new(name, parameter_type)
        action.connect('activate', callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f'app.{name}', shortcuts)


def main(version: str) -> int:
    faulthandler.enable()
    prefer_nvidia_gpu(Gio.Settings(schema_id=APPLICATION_ID).get_boolean('prefer-discrete-gpu'))
    return ChelseaApplication(version).run(sys.argv)
