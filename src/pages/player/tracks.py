import asyncio
from gettext import gettext as _

from gi.repository import Gio, GLib, Gtk

from ...core.formats import duration_text

MAX_ADDON_SUBTITLES = 60


def track_label(track: dict) -> str:
    parts = [track.get("title") or "", track.get("lang") or ""]
    label = " · ".join(part for part in parts if part)
    if track.get("codec"):
        label = f"{label} ({track['codec']})" if label else track["codec"]
    return label or _("Track {}").format(track.get("id"))


class TrackController:

    def __init__(self, progress_scale, subtitles_menu_btn, audio_tracks_menu_btn,
                 video_tracks_menu_btn, chapters_menu_btn, preferred_subtitles: list[str],
                 hide_other_subtitles: bool, on_seek, on_set_track, on_set_sub_visibility,
                 on_add_subtitle, on_remember_track, get_chapter, get_sub_visibility, get_sid):
        self.progress_scale = progress_scale
        self.subtitles_menu_btn = subtitles_menu_btn
        self.audio_tracks_menu_btn = audio_tracks_menu_btn
        self.video_tracks_menu_btn = video_tracks_menu_btn
        self.chapters_menu_btn = chapters_menu_btn
        self.preferred_subtitles = preferred_subtitles
        self.hide_other_subtitles = hide_other_subtitles
        self.on_seek = on_seek
        self.on_set_track = on_set_track
        self.on_set_sub_visibility = on_set_sub_visibility
        self.on_add_subtitle = on_add_subtitle
        self.on_remember_track = on_remember_track
        self.get_chapter = get_chapter
        self.get_sub_visibility = get_sub_visibility
        self.get_sid = get_sid

        self.tracks = []
        self.chapters = []
        self.addon_subtitles = []
        self.subtitles_task = None
        self.actions = self._build_actions()
        self.update_track_menus()

    def _build_actions(self) -> Gio.SimpleActionGroup:
        group = Gio.SimpleActionGroup()
        for name in ("audio", "subtitle", "video"):
            action = Gio.SimpleAction.new_stateful(name, GLib.VariantType.new("s"), GLib.Variant("s", "auto"))
            action.connect("change-state", self.on_track_selected)
            group.add_action(action)
        addon_subtitle = Gio.SimpleAction.new("addon-subtitle", GLib.VariantType.new("i"))
        addon_subtitle.connect("activate", self.on_addon_subtitle)
        group.add_action(addon_subtitle)
        chapter = Gio.SimpleAction.new_stateful("chapter", GLib.VariantType.new("i"), GLib.Variant("i", 0))
        chapter.connect("change-state", self.on_chapter_selected)
        group.add_action(chapter)
        return group

    def is_preferred(self, lang: str | None) -> bool:
        return (lang or "").lower() in self.preferred_subtitles

    def shows_subtitle(self, lang: str | None) -> bool:
        if not self.hide_other_subtitles or not self.preferred_subtitles:
            return True
        return self.is_preferred(lang)

    def set_tracks(self, tracks: list | None):
        self.tracks = tracks or []
        self.update_track_menus()

    def set_chapters(self, chapters: list | None):
        self.chapters = sorted(chapters or [], key=lambda chapter: chapter.get("time", 0))
        self.update_chapters_menu()

    def sync_chapter_state(self):
        chapter = self.get_chapter()
        self.actions.lookup_action("chapter").set_state(GLib.Variant("i", max(chapter, 0)))

    def sync_track_state(self, prop_name: str, value):
        action = {"aid": "audio", "sid": "subtitle", "vid": "video"}[prop_name]
        self.actions.lookup_action(action).set_state(GLib.Variant("s", str(value) if value else "no"))
        if prop_name == "sid":
            self.update_subtitle_icon()
        elif prop_name == "aid":
            self.audio_tracks_menu_btn.set_icon_name(
                "cine-audio-symbolic" if value else "cine-audio-off-symbolic")

    def update_subtitle_icon(self) -> str:
        visible = self.get_sub_visibility()
        selected = self.get_sid()
        icon = "cine-subtitles-symbolic" if visible and selected else "cine-subtitles-off-symbolic"
        self.subtitles_menu_btn.set_icon_name(icon)
        return icon

    def update_track_menus(self):
        menus = {"audio": Gio.Menu(), "sub": Gio.Menu(), "video": Gio.Menu()}
        menus["sub"].append(_("None"), "player.subtitle::no")
        actions = {"audio": "audio", "sub": "subtitle", "video": "video"}
        counts = {"audio": 0, "sub": 0, "video": 0}
        for track in self.tracks:
            kind = track.get("type")
            if kind not in menus:
                continue
            if kind == "sub" and track.get("lang") and not self.shows_subtitle(track.get("lang")):
                continue
            menus[kind].append(track_label(track), f"player.{actions[kind]}::{track.get('id')}")
            counts[kind] += 1
        addon_section = Gio.Menu()
        for index, subtitle in enumerate(self.addon_subtitles):
            if subtitle is None:
                continue
            item = Gio.MenuItem.new(f"{subtitle.lang or _('Unknown')} · {subtitle.source_name}", None)
            item.set_action_and_target_value("player.addon-subtitle", GLib.Variant("i", index))
            addon_section.append_item(item)
        if addon_section.get_n_items():
            menus["sub"].append_section(_("From Addons"), addon_section)
        self.audio_tracks_menu_btn.set_menu_model(menus["audio"])
        self.subtitles_menu_btn.set_menu_model(menus["sub"])
        self.video_tracks_menu_btn.set_menu_model(menus["video"])
        self.audio_tracks_menu_btn.set_visible(counts["audio"] > 0)
        self.audio_tracks_menu_btn.set_sensitive(counts["audio"] > 1)
        self.video_tracks_menu_btn.set_visible(counts["video"] > 1)

    def update_chapters_menu(self):
        self.progress_scale.clear_marks()
        menu = Gio.Menu()
        for index, chapter in enumerate(self.chapters):
            title = chapter.get("title") or _("Chapter {}").format(index + 1)
            item = Gio.MenuItem.new(f"{duration_text(chapter.get('time', 0))}  {title}", None)
            item.set_action_and_target_value("player.chapter", GLib.Variant("i", index))
            menu.append_item(item)
            if chapter.get("time") is not None:
                self.progress_scale.add_mark(chapter["time"], Gtk.PositionType.TOP, None)
        self.chapters_menu_btn.set_menu_model(menu)
        self.chapters_menu_btn.set_visible(bool(self.chapters))

    def on_chapter_selected(self, action, value):
        index = value.get_int32()
        if 0 <= index < len(self.chapters):
            self.on_seek(self.chapters[index].get("time", 0))
        action.set_state(value)

    def on_track_selected(self, action, value):
        action.set_state(value)
        prop = {"audio": "aid", "subtitle": "sid", "video": "vid"}[action.get_name()]
        self.on_remember_track(action.get_name(), value.get_string(), self.tracks)
        if prop == "sid" and value.get_string() != "no":
            self.on_set_sub_visibility(True)
        self.on_set_track(prop, value.get_string())

    def load_addon_subtitle(self, index: int, select: bool = True):
        if not (0 <= index < len(self.addon_subtitles)):
            return
        subtitle = self.addon_subtitles[index]
        if subtitle is None:
            return
        title = f"{subtitle.lang} · {subtitle.source_name}"
        self.on_add_subtitle(subtitle.url, title, subtitle.lang, select=select)
        self.addon_subtitles[index] = None
        self.update_track_menus()

    def on_addon_subtitle(self, action, value):
        self.load_addon_subtitle(value.get_int32())

    def start_addon_subtitles(self, integration, tracked: bool, meta_type: str, video_id: str, filename: str = ""):
        self.cancel()
        if not tracked:
            return None
        self.subtitles_task = asyncio.create_task(
            self.load_addon_subtitles(integration, meta_type, video_id, filename))
        return self.subtitles_task

    async def load_addon_subtitles(self, integration, meta_type: str, video_id: str, filename: str = ""):
        extra = {"filename": filename} if filename else {}
        try:
            subtitles = await integration.getSubtitles(meta_type, video_id, **extra)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"player: subtitles failed: {error}")
            return
        finally:
            if self.subtitles_task is asyncio.current_task():
                self.subtitles_task = None
        subtitles = [subtitle for subtitle in subtitles if self.shows_subtitle(subtitle.lang)]
        subtitles.sort(key=lambda item: (not self.is_preferred(item.lang), item.lang))
        self.addon_subtitles = subtitles[:MAX_ADDON_SUBTITLES]
        self.update_track_menus()
        if self.addon_subtitles and self.is_preferred(self.addon_subtitles[0].lang):
            has_preferred = any(track.get("type") == "sub" and self.is_preferred(track.get("lang"))
                                for track in self.tracks)
            if not has_preferred:
                self.load_addon_subtitle(0, select=True)

    def cancel(self):
        if self.subtitles_task:
            self.subtitles_task.cancel()
            self.subtitles_task = None

    def reset(self):
        self.cancel()
        self.tracks = []
        self.chapters = []
        self.addon_subtitles = []
        self.update_track_menus()
        self.update_chapters_menu()
