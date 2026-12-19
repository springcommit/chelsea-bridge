from gettext import gettext as _

from gi.repository import GObject, Gtk

from ..integrations import models

POSTER_RATIOS = {
    "poster": 0.667,
    "square": 1.0,
    "landscape": 1.778,
}


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/card.ui')
class Card(Gtk.Box):
    __gtype_name__ = "ChelseaCard"

    model = GObject.Property(type=models.Meta)
    show_title = GObject.Property(type=bool, default=True)
    poster_width = GObject.Property(type=int, default=185)
    removable = GObject.Property(type=bool, default=False)
    remove_tooltip = GObject.Property(type=str, default=_("Remove from Watched"))

    remove_revealer = Gtk.Template.Child()
    remove_button = Gtk.Template.Child()

    __gsignals__ = {
        "remove-clicked": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, model=None, **kwargs):
        super().__init__(**kwargs)
        self.task = None
        self.item = None
        self._motion = None
        self._button_focus = None
        self.connect("notify::removable", self._on_removable_changed)
        if model is not None:
            self.model = model
        if self.removable:
            self._ensure_hover_controllers()

    def _ensure_hover_controllers(self):
        if self._motion is None:
            self._motion = Gtk.EventControllerMotion()
            self._motion.connect("notify::contains-pointer", lambda *args: self._sync_remove_visible())
            self.add_controller(self._motion)
        if self._button_focus is None:
            self._button_focus = Gtk.EventControllerFocus()
            self._button_focus.connect("notify::contains-focus", lambda *args: self._sync_remove_visible())
            self.remove_button.add_controller(self._button_focus)

    def _on_removable_changed(self, *args):
        if self.removable:
            self._ensure_hover_controllers()
        self._sync_remove_visible()

    def _sync_remove_visible(self):
        hovered = self._motion.contains_pointer() if self._motion is not None else False
        focused = self._button_focus.contains_focus() if self._button_focus is not None else False
        show = bool(self.removable and (hovered or focused))
        self.remove_revealer.set_can_target(show)
        self.remove_revealer.set_reveal_child(show)

    def reset_remove_state(self):
        self.remove_revealer.set_can_target(False)
        self.remove_revealer.set_reveal_child(False)

    @Gtk.Template.Callback()
    def poster_ratio(self, obj, shape):
        return POSTER_RATIOS.get(shape or "poster", POSTER_RATIOS["poster"])

    @Gtk.Template.Callback()
    def image_page(self, obj, paintable):
        return "image" if paintable is not None else "empty"

    @Gtk.Template.Callback()
    def has_progress(self, obj, progress):
        return progress > 0.0

    @Gtk.Template.Callback()
    def on_remove_clicked(self, button):
        self.emit("remove-clicked")
