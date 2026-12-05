from gi.repository import GObject, Gtk

from ...integrations import models


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/addons/addon_row.ui')
class AddonRow(Gtk.Box):
    __gtype_name__ = "ChelseaAddonRow"

    model = GObject.Property(type=models.Addon)

    __gsignals__ = {
        "configure-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "install-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "remove-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.task = None

    @Gtk.Template.Callback()
    def action_page(self, obj, busy, installed, is_protected):
        if busy:
            return "busy"
        if not installed:
            return "install"
        return "required" if is_protected else "remove"

    @Gtk.Template.Callback()
    def on_configure_clicked(self, button):
        self.emit("configure-requested", self.model)

    @Gtk.Template.Callback()
    def on_action_clicked(self, button):
        addon = self.model
        if addon.installed:
            self.emit("remove-requested", addon)
        elif addon.configuration_required:
            self.emit("configure-requested", addon)
        else:
            self.emit("install-requested", addon)
