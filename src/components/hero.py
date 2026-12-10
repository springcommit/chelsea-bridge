from gettext import gettext as _

from gi.repository import Gdk, Gio, GLib, GObject, Gtk

from ..integrations import models


MAX_PEOPLE = 6
LOGO_MAX_WIDTH = 280
LOGO_MAX_HEIGHT = 90


class HeroLogo(Gtk.Widget):
    __gtype_name__ = "ChelseaHeroLogo"

    paintable = GObject.Property(type=Gdk.Paintable)
    max_width = GObject.Property(type=int, default=LOGO_MAX_WIDTH)
    max_height = GObject.Property(type=int, default=LOGO_MAX_HEIGHT)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        for name in ("paintable", "max-width", "max-height"):
            self.connect(f"notify::{name}", lambda *args: self.queue_resize())

    def logo_size(self):
        ratio = self.paintable.get_intrinsic_aspect_ratio() if self.paintable is not None else 0
        if ratio <= 0:
            return 0, 0
        height = self.max_height
        width = height * ratio
        if width > self.max_width:
            width = self.max_width
            height = width / ratio
        return round(width), round(height)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        width, height = self.logo_size()
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 0, width, -1, -1
        if for_size < 0:
            return 0, height, -1, -1
        if for_size < width:
            height = round(height * for_size / width)
        return height, height, -1, -1

    def do_snapshot(self, snapshot):
        if self.paintable is not None:
            self.paintable.snapshot(snapshot, self.get_width(), self.get_height())


def link_markup(text: str) -> str:
    escaped = GLib.markup_escape_text(text)
    return f'<a href="{escaped}"><span weight="normal">{escaped}</span></a>'


def people_markup(names: list) -> str:
    return ", ".join(link_markup(name) for name in names)


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/hero.ui')
class Hero(Gtk.Overlay):
    __gtype_name__ = "ChelseaHero"

    content = Gtk.Template.Child()

    model = GObject.Property(type=models.Meta)
    play_label = GObject.Property(type=str, default=_("Play"))
    panel_label = GObject.Property(type=str, default="")
    panel_tooltip = GObject.Property(type=str, default="")
    min_height = GObject.Property(type=int, default=400)
    description_lines = GObject.Property(type=int, default=3)
    compact = GObject.Property(type=bool, default=False)
    show_people = GObject.Property(type=bool, default=False)
    auto_load = GObject.Property(type=bool, default=True)

    __gsignals__ = {
        "play": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "open-panel": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "activated": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "search-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.images = Gio.Application.get_default().images
        self.tasks = []
        self._loaded_urls = None
        self.set_measure_overlay(self.content, True)
        self.connect("notify::model", self._on_model_changed)
        if self.auto_load:
            self.load_images()

    def _on_model_changed(self, *args):
        if self.auto_load:
            self.load_images()

    def load_images(self):
        model = self.model
        urls = (model, model.background, model.logo) if model is not None else None
        if urls == self._loaded_urls:
            return
        self._loaded_urls = urls
        previous = self.tasks
        self.tasks = []
        if model is not None:
            for url_property, target, max_width, max_height in (
                ("background", "background_paintable", 1920, 0),
                ("logo", "logo_paintable", 600, 200),
            ):
                task = self.images.startThumbnail(
                    model, url_property, target, priority=True,
                    max_width=max_width, max_height=max_height,
                )
                self.tasks.append((model, target, task))
        for prev_model, target, task in previous:
            self.images.stopThumbnail(prev_model, task, target)

    def cancel(self):
        self._loaded_urls = None
        for model, target, task in self.tasks:
            self.images.stopThumbnail(model, task, target)
        self.tasks = []

    @Gtk.Template.Callback()
    def on_hero_clicked(self, gesture, n_press, x, y):
        self.emit("activated")

    @Gtk.Template.Callback()
    def image_page(self, obj, paintable):
        return "image" if paintable is not None else "empty"

    @Gtk.Template.Callback()
    def title_page(self, obj, logo):
        return "logo" if logo is not None else "title"

    @Gtk.Template.Callback()
    def people_visible(self, obj, show, cast, directors):
        return show and bool(cast or directors)

    @Gtk.Template.Callback()
    def people_text(self, obj, show, cast, directors):
        if not show:
            return ""
        lines = []
        if directors:
            names = people_markup(directors[:MAX_PEOPLE])
            lines.append(f"<b>{GLib.markup_escape_text(_('Director'))}</b>  {names}")
        if cast:
            names = people_markup(cast[:MAX_PEOPLE])
            lines.append(f"<b>{GLib.markup_escape_text(_('Cast'))}</b>  {names}")
        return "\n".join(lines)

    @Gtk.Template.Callback()
    def on_search_link(self, label, text):
        self.emit("search-requested", text)
        return True

    @Gtk.Template.Callback()
    def on_play_clicked(self, button):
        self.emit("play")

    @Gtk.Template.Callback()
    def on_panel_clicked(self, button):
        self.emit("open-panel")

    @Gtk.Template.Callback()
    def panel_visible(self, obj, compact, label):
        return not compact and bool(label)

    def _integration(self, meta_id: str | None = None):
        if meta_id is None:
            meta_id = self.model.id if self.model is not None else ""
        return Gio.Application.get_default().media.for_meta(meta_id or "")

    @Gtk.Template.Callback()
    def on_library_clicked(self, button):
        integration = self._integration()
        integration.runInBackground(integration.setInLibrary(self.model, not self.model.in_library))

    @Gtk.Template.Callback()
    def on_trailer_clicked(self, button):
        trailer = self.model.trailer
        uri = trailer if "://" in trailer else f"https://www.youtube.com/watch?v={trailer}"
        Gio.Application.get_default().activate_action("open_uri", GLib.Variant("s", uri))

    @Gtk.Template.Callback()
    def library_visible(self, obj, compact, meta_id):
        return not compact and self._integration(meta_id).supports_library

    @Gtk.Template.Callback()
    def compact_library_visible(self, obj, compact, meta_id):
        return compact and self._integration(meta_id).supports_library

    @Gtk.Template.Callback()
    def trailer_visible(self, obj, compact, trailer):
        return not compact and bool(trailer)

    @Gtk.Template.Callback()
    def has_text(self, obj, text):
        return bool(text)

    @Gtk.Template.Callback()
    def info_text(self, obj, release, runtime, rating, genres):
        parts = [GLib.markup_escape_text(part) for part in (release, runtime) if part]
        if rating:
            parts.append(GLib.markup_escape_text("★ " + rating))
        parts.extend(link_markup(genre) for genre in (genres or [])[:3])
        return "  ·  ".join(parts)

    @Gtk.Template.Callback()
    def library_icon(self, obj, in_library):
        return "heart-filled-symbolic" if in_library else "heart-outline-thick-symbolic"

    @Gtk.Template.Callback()
    def library_label(self, obj, in_library):
        return _("In Library") if in_library else _("Add to Library")

    @Gtk.Template.Callback()
    def library_tooltip(self, obj, in_library):
        return _("Remove from your library") if in_library else _("Save to your library")
