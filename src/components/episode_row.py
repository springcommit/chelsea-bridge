from gettext import gettext as _

from gi.repository import Gio, GObject, Gtk

from ..core.formats import release_date
from ..integrations import models

THUMBNAIL_HEIGHT = 90


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/episode_row.ui')
class EpisodeRow(Gtk.ListBoxRow):
    __gtype_name__ = "ChelseaEpisodeRow"

    video = GObject.Property(type=models.Video)

    def __init__(self, video: models.Video, **kwargs):
        super().__init__(video=video, **kwargs)
        self.images = Gio.Application.get_default().images
        self.task = None
        self.loaded = False

    def do_map(self):
        Gtk.ListBoxRow.do_map(self)
        if not self.loaded:
            self.task = self.images.startThumbnail(
                self.video, "thumbnail", "paintable", max_height=THUMBNAIL_HEIGHT * 2,
            )
            self.loaded = True

    def stop_thumbnail(self):
        if self.loaded:
            self.images.stopThumbnail(self.video, self.task)
            self.task = None
            self.loaded = False

    def do_unmap(self):
        self.stop_thumbnail()
        Gtk.ListBoxRow.do_unmap(self)

    def do_unrealize(self):
        self.stop_thumbnail()
        Gtk.ListBoxRow.do_unrealize(self)

    @Gtk.Template.Callback()
    def title_text(self, obj, episode, title):
        if episode:
            return f"{episode}. {title or _('Episode {}').format(episode)}"
        return title

    @Gtk.Template.Callback()
    def overview_text(self, obj, overview):
        return " ".join((overview or "").split())

    @Gtk.Template.Callback()
    def date_text(self, obj, released):
        return release_date(released)

    @Gtk.Template.Callback()
    def has_text(self, obj, text):
        return bool(text)

    @Gtk.Template.Callback()
    def row_opacity(self, obj, watched):
        return 0.55 if watched else 1.0

    @Gtk.Template.Callback()
    def image_page(self, obj, paintable):
        return "image" if paintable is not None else "empty"

    @Gtk.Template.Callback()
    def has_progress(self, obj, progress):
        return progress > 0.0

    @Gtk.Template.Callback()
    def thumbnail_width(self, obj, paintable):
        ratio = paintable.get_intrinsic_aspect_ratio() if paintable is not None else 0
        if ratio <= 0:
            ratio = 16 / 9
        return round(THUMBNAIL_HEIGHT * ratio)

    @Gtk.Template.Callback()
    def on_query_tooltip(self, label, x, y, keyboard, tooltip):
        if not label.get_layout().is_ellipsized():
            return False
        tooltip.set_text(label.get_label())
        return True
