import asyncio
import re
from gettext import gettext as _

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from ...components import EpisodesPanel, Hero, Row
from ...core.formats import episode_code
from ...integrations import models
from .fix_match_dialog import FixMatchDialog


def stream_matcher(settings):
    if settings.get_string("autoplay") != "match":
        return None
    try:
        return re.compile(settings.get_string("autoplay-pattern"), re.IGNORECASE)
    except re.error:
        return None


async def choose_stream(integration, meta_type: str, video_id: str, matcher) -> models.Stream | None:
    async for source, streams in integration.iterStreams(meta_type, video_id):
        for stream in streams:
            if stream.is_external:
                continue
            if matcher is None or matcher.search(f"{stream.name} {stream.title}"):
                return stream
    return None


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/details/page.ui')
class DetailsPage(Adw.NavigationPage):
    __gtype_name__ = "ChelseaDetailsPage"

    meta = GObject.Property(type=models.Meta)
    play_label = GObject.Property(type=str, default=_("Play"))
    panel_title = GObject.Property(type=str, default="")
    panel_tooltip = GObject.Property(type=str, default="")

    split_view = Gtk.Template.Child()
    panel = Gtk.Template.Child()
    stack = Gtk.Template.Child()
    error_page = Gtk.Template.Child()
    hero = Gtk.Template.Child()
    details_box = Gtk.Template.Child()
    scroller = Gtk.Template.Child()
    title_menu_button = Gtk.Template.Child()

    def __init__(self, meta: models.Meta, play: bool = False, **kwargs):
        super().__init__(meta=meta, **kwargs)
        app = Gio.Application.get_default()
        self.app = app
        self.settings = app.settings
        self.integration = app.media.for_meta(meta.id)
        self.play_task = None
        self.play_when_loaded = play
        self.task = None
        self.library_handler = self.integration.connect(
            "notify::library-revision", lambda *args: self.update_play_label())
        self.connect("unrealize", lambda page: self.cleanup())
        close = Gio.SimpleAction.new("close", None)
        close.connect("activate", lambda action, value: self.split_view.set_show_sidebar(False))
        group = Gio.SimpleActionGroup()
        group.add_action(close)
        self.insert_action_group("panel", group)
        self.similar_row = None
        self.scroller.get_vadjustment().connect("notify::page-size", self.on_page_size_changed)
        if self.integration.supports_fix_match or self.integration.supports_trash:
            self.add_title_actions()
        self.update_play_label()
        self.load()

    def on_page_size_changed(self, adjustment, pspec):
        self.hero.set_property("min-height", round(adjustment.get_page_size()))

    def add_title_actions(self):
        group = Gio.SimpleActionGroup()
        for name, callback in (("fix-match", self.on_fix_match), ("trash", self.on_trash)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            group.add_action(action)
        self.insert_action_group("title", group)
        self.title_menu_button.set_visible(True)

    def on_fix_match(self, action, value):
        FixMatchDialog(self.meta).present(self)

    def on_trash(self, action, value):
        dialog = Adw.AlertDialog(
            heading=_("Move {} to the Trash?").format(self.meta.name),
            body=_("Its downloaded files are moved to the trash, so you can still restore them."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("trash", _("Move to Trash"))
        dialog.set_response_appearance("trash", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self.on_trash_response)
        dialog.present(self)

    def on_trash_response(self, dialog, response):
        if response == "trash":
            self.integration.runInBackground(self.trash_title())

    async def trash_title(self):
        await self.integration.removeTitle(self.meta)
        self.app.downloads.forget_missing()
        self.show_toast(_("Moved {} to the trash").format(self.meta.name))
        self.get_root().pop_page()

    async def load_similar(self):
        try:
            metas = await self.integration.similarTo(self.meta)
        except Exception as error:
            print(f"details: no similar titles: {error}")
            return
        if not metas:
            return
        if self.similar_row is None:
            self.similar_row = Row(_("More Like This"), margin_start=12, margin_end=12, margin_bottom=18)
            self.details_box.append(self.similar_row)
        self.similar_row.set_items(metas)

    @Gtk.Template.Callback()
    def on_search_requested(self, hero, text):
        self.app.activate_action("search_for", GLib.Variant("s", text))

    def cleanup(self):
        if self.task:
            self.task.cancel()
        if self.play_task:
            self.play_task.cancel()
        self.hero.cancel()
        if self.library_handler:
            self.integration.disconnect(self.library_handler)
            self.library_handler = 0

    def load(self):
        self.stack.set_visible_child_name("content" if self.meta.initialized else "loading")
        self.task = asyncio.create_task(self.fetch())

    async def fetch(self):
        try:
            await self.integration.getMeta(self.meta.type, self.meta.id)
        except Exception as error:
            print(f"details: {error}")
            self.error_page.set_description(str(error))
            self.stack.set_visible_child_name("error")
            return
        self.hero.load_images()
        self.panel.set_meta(self.meta, self.integration)
        if self.integration.supports_similar:
            self.integration.runInBackground(self.load_similar())
        self.update_play_label()
        self.stack.set_visible_child_name("content")
        if self.play_when_loaded:
            self.play_when_loaded = False
            self.on_play(self.hero)

    def resume_target(self):
        item = self.integration.libraryItem(self.meta.id)
        if self.meta.is_series:
            if item and item.video_id:
                video = self.integration.getModel('Video', item.video_id)
                if video is not None:
                    return video, item.time_offset > 0
            regular = [video for video in self.meta.videos if video.season > 0] or list(self.meta.videos)
            return (regular[0] if regular else None), False
        return None, bool(item and item.time_offset > 0)

    def update_panel(self, resume: bool = False):
        if not resume:
            self.panel_title = ""
            self.panel_tooltip = ""
        elif self.meta.is_series:
            self.panel_title = _("Episodes")
            self.panel_tooltip = _("Browse episodes")
        else:
            self.panel_title = _("Streams")
            self.panel_tooltip = _("Browse available streams")

    def update_play_label(self):
        video, resume = self.resume_target()
        if video is not None:
            code = episode_code(video)
            self.play_label = _("Resume {}").format(code) if resume else _("Play {}").format(code)
        else:
            self.play_label = _("Resume") if resume else _("Play")
        self.update_panel(resume)

    @Gtk.Template.Callback()
    def on_open_panel(self, hero):
        opening = not self.split_view.get_show_sidebar()
        if opening:
            self.panel.show_episodes()
        self.split_view.set_show_sidebar(opening)

    @Gtk.Template.Callback()
    def on_play(self, hero):
        video, resume = self.resume_target()
        if self.meta.is_series and video is None:
            return
        video_id = video.id if video is not None else (self.meta.default_video_id or self.meta.id)
        if resume and self.settings.get_boolean("instant-resume"):
            stream = self.app.playback_memory.last_stream(self.meta.id, video_id)
            if stream is not None:
                self.play_stream(video, video_id, stream)
                return
        if self.settings.get_string("autoplay") != "manual":
            self.play_task = asyncio.create_task(self.autoplay(video, video_id))
            return
        self.show_streams(video)

    def show_streams(self, video: models.Video | None):
        self.panel.show_streams(video)
        self.split_view.set_show_sidebar(True)

    def play_stream(self, video: models.Video | None, video_id: str, stream: models.Stream):
        self.app.play_stream(self.meta, video, video_id, stream)

    def show_toast(self, message: str):
        self.app.activate_action("show_toast", GLib.Variant("s", message))

    async def autoplay(self, video: models.Video | None, video_id: str):
        self.show_toast(_("Finding a stream"))
        stream = await choose_stream(self.integration, self.meta.type, video_id, stream_matcher(self.settings))
        if stream is not None:
            self.play_stream(video, video_id, stream)
            return
        self.show_toast(_("No stream matched, pick one yourself"))
        self.show_streams(video)

    @Gtk.Template.Callback()
    def on_retry_clicked(self, button):
        self.load()
