import math
from gettext import gettext as _

import gi

gi.require_foreign("cairo")
from gi.repository import Adw, Gio, GObject, Graphene, Gtk

from ...core.formats import episode_code
from ...integrations import models

COUNTDOWN_MS = 10_000
RING_WIDTH = 2.5


class CountdownRing(Gtk.Widget):
    __gtype_name__ = "ChelseaCountdownRing"

    fraction = GObject.Property(type=float, default=1.0)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.connect("notify::fraction", lambda *args: self.queue_draw())

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        context = snapshot.append_cairo(Graphene.Rect().init(0, 0, width, height))
        color = self.get_color()
        context.set_source_rgba(color.red, color.green, color.blue, color.alpha)
        context.set_line_width(RING_WIDTH)
        radius = min(width, height) / 2 - RING_WIDTH
        start = -math.pi / 2
        context.arc(width / 2, height / 2, radius, start, start + 2 * math.pi * self.fraction)
        context.stroke()


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/player/up_next.ui')
class UpNext(Gtk.Box):
    __gtype_name__ = "ChelseaUpNext"

    thumbnail = Gtk.Template.Child()
    thumbnail_clamp = Gtk.Template.Child()
    code_label = Gtk.Template.Child()
    title_label = Gtk.Template.Child()
    ring = Gtk.Template.Child()

    __gsignals__ = {
        "play": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, images=None, **kwargs):
        super().__init__(**kwargs)
        self.images = images
        self.video = None
        self.image_task = None
        target = Adw.PropertyAnimationTarget.new(self.ring, "fraction")
        self.countdown = Adw.TimedAnimation.new(self.ring, 1.0, 0.0, COUNTDOWN_MS, target)
        self.countdown.set_easing(Adw.Easing.LINEAR)
        self.countdown.connect("done", self.on_countdown_done)

    def start(self, video: models.Video):
        self.stop_image()
        if self.images is None:
            self.images = Gio.Application.get_default().images
        self.video = video
        self.code_label.set_label(_("Up Next · {}").format(episode_code(video)).upper())
        self.title_label.set_label(video.title or episode_code(video))
        self.image_task = self.images.startThumbnail(video, "thumbnail", "paintable", max_height=180)
        self.thumbnail.set_paintable(video.paintable)
        self.thumbnail_handler = video.connect(
            "notify::paintable", lambda video, pspec: self.thumbnail.set_paintable(video.paintable))
        self.thumbnail_clamp.set_visible(bool(video.thumbnail))
        self.set_visible(True)
        self.countdown.reset()
        self.countdown.play()

    def stop_image(self):
        if self.video is not None:
            self.video.disconnect(self.thumbnail_handler)
            self.images.stopThumbnail(self.video, self.image_task)
            self.video = None

    def close(self):
        self.countdown.reset()
        self.stop_image()
        self.set_visible(False)

    def on_countdown_done(self, animation):
        if self.get_visible():
            self.close()
            self.emit("play")

    @Gtk.Template.Callback()
    def on_play_clicked(self, button):
        self.close()
        self.emit("play")

    @Gtk.Template.Callback()
    def on_cancel_clicked(self, button):
        self.close()
