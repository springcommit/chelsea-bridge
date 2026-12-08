from gi.repository import GLib, Gtk

from ...core.formats import duration_text
from .thumbnail import ThumbPreview

THUMB_WIDTH = 200
THUMB_SIZE = 168


class SeekPreviewController:

    def __init__(self, page, video_overlay, progress_scale, hwdec_enabled,
                 get_video_dimensions, get_duration, get_chapters, is_fine_tuning, on_seek):
        self.page = page
        self.video_overlay = video_overlay
        self.progress_scale = progress_scale
        self.hwdec_enabled = hwdec_enabled
        self.get_video_dimensions = get_video_dimensions
        self.get_duration = get_duration
        self.get_chapters = get_chapters
        self.is_fine_tuning = is_fine_tuning
        self.on_seek = on_seek

        self.thumb = None
        self.thumb_loaded = True
        self._pending_url = ""
        self._pending_headers = None
        self._thumb_dirty = False
        self.thumb_timer_source = 0
        self.thumb_width = THUMB_WIDTH
        self.hover_time = 0.0
        self.chapter_start = None
        self.last_progress_motion = None
        self.closed = False

        self.time_tooltip_label = None
        self.label_layer = None
        self.label_revealer = None
        self.thumb_frame = None
        self.thumb_layer = None
        self.thumb_revealer = None
        self.setup_overlays()

    def setup_overlays(self):
        self.time_tooltip_label = Gtk.Label(use_markup=True, justify=Gtk.Justification.CENTER)
        self.time_tooltip_label.add_css_class("numeric")

        def layer_and_revealer(child, margin_bottom):
            layer = Gtk.Fixed(valign=Gtk.Align.END, margin_bottom=margin_bottom,
                              can_focus=False, can_target=False)
            revealer = Gtk.Revealer(css_name="time-tooltip", transition_duration=175,
                                    transition_type=Gtk.RevealerTransitionType.CROSSFADE)
            revealer.set_child(child)
            layer.put(revealer, 0, 0)
            self.video_overlay.add_overlay(layer)
            return layer, revealer

        self.label_layer, self.label_revealer = layer_and_revealer(self.time_tooltip_label, 38)
        self.thumb_frame = Gtk.Frame()
        self.thumb_layer, self.thumb_revealer = layer_and_revealer(self.thumb_frame, 72)

        hover = Gtk.EventControllerMotion()
        hover.connect("enter", self.reset_motion)
        hover.connect("motion", self.on_motion)
        hover.connect("leave", self.hide)
        self.progress_scale.add_controller(hover)

    def reset_for_stream(self):
        self.cancel_timer()
        self._pending_url = ""
        self._pending_headers = None
        self._thumb_dirty = False
        self.thumb_loaded = False
        if self.thumb is not None:
            self.thumb.stop()

    def cancel_timer(self):
        if self.thumb_timer_source:
            GLib.source_remove(self.thumb_timer_source)
            self.thumb_timer_source = 0

    def schedule_thumbnails(self, url: str, headers: dict | None):
        if self.thumb_loaded:
            return
        self.thumb_loaded = True
        self.cancel_timer()
        self._pending_url = url or ""
        self._pending_headers = headers
        self._thumb_dirty = bool(self._pending_url)

    def ensure_thumbnails(self):
        if not self._thumb_dirty or self.closed or not self._pending_url:
            return
        self._thumb_dirty = False
        self._setup_thumbnails(self._pending_url, self._pending_headers)

    def _setup_thumbnails(self, url: str, headers: dict | None):
        self.thumb_timer_source = 0
        if self.closed or not url:
            return GLib.SOURCE_REMOVE
        width, height = self.get_video_dimensions()
        width = width or 1280
        height = height or 720
        if width >= height:
            thumb_width = THUMB_WIDTH
            thumb_height = int(height / width * thumb_width)
            if thumb_height == thumb_width:
                thumb_width = thumb_height = THUMB_SIZE
        else:
            thumb_height = THUMB_SIZE
            thumb_width = int(width / height * thumb_height)
        if self.thumb is None:
            self.thumb = ThumbPreview("no")
            self.thumb_frame.set_child(self.thumb)
            self.thumb.realize()
        self.thumb_width = thumb_width
        self.thumb.set_size_request(thumb_width, thumb_height)
        self.thumb.load(url, headers)
        return GLib.SOURCE_REMOVE

    def hide(self, *args):
        self.label_revealer.set_reveal_child(False)
        self.thumb_revealer.set_reveal_child(False)

    def reset_motion(self, *args):
        self.last_progress_motion = None

    def move_tooltip(self, revealer, layer, x, width):
        position = max(0, min(x - width / 2 + 23, self.page.get_width() - width))
        layer.move(revealer, position, 0)

    def on_motion(self, controller, x, y):
        if (x, y) == self.last_progress_motion:
            return
        self.last_progress_motion = (x, y)
        if self.is_fine_tuning():
            self.hide()
            return
        scale_width = self.progress_scale.get_width()
        duration = self.get_duration()
        if scale_width <= 0 or duration <= 0:
            return
        self.hover_time = max(0.0, min(1.0, x / scale_width)) * duration
        title = None
        self.chapter_start = None
        for chapter in self.get_chapters():
            if chapter.get("time", 0) <= self.hover_time:
                title = chapter.get("title")
                self.chapter_start = chapter.get("time", 0)
        text = duration_text(self.hover_time)
        if title:
            text = f"{text} ‐ <b>{GLib.markup_escape_text(title)}</b>"
        self.time_tooltip_label.set_markup(text)
        self.label_revealer.set_reveal_child(True)
        label_width = self.label_revealer.get_preferred_size()[1].width
        self.move_tooltip(self.label_revealer, self.label_layer, x, label_width)
        self.ensure_thumbnails()
        if self.thumb is not None:
            self.thumb_revealer.set_reveal_child(True)
            self.move_tooltip(self.thumb_revealer, self.thumb_layer, x, self.thumb_width + 12)
            self.thumb.seek(self.hover_time)

    def go_to_chapter_start(self, *args):
        if self.chapter_start is not None:
            self.on_seek(self.chapter_start)

    def shutdown(self):
        self.closed = True
        self.cancel_timer()
        if self.thumb is not None:
            self.thumb.shutdown()
