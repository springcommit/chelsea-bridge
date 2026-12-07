from gettext import gettext as _

from gi.repository import Gio, GLib, GObject, Gtk

from ...core.formats import rate_text
from ...integrations import models

RUNNING_STATES = ("downloading", "queued")


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/downloads/download_row.ui')
class DownloadRow(Gtk.Box):
    __gtype_name__ = "ChelseaDownloadRow"

    model = GObject.Property(type=models.Download)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.downloads = Gio.Application.get_default().downloads

    @Gtk.Template.Callback()
    def has_text(self, obj, text):
        return bool(text)

    @Gtk.Template.Callback()
    def is_unfinished(self, obj, state):
        return state != "done"

    @Gtk.Template.Callback()
    def status_text(self, obj, state, downloaded, size, speed):
        if state == "done":
            return GLib.format_size(size or downloaded)
        if state == "queued":
            return _("Queued")
        if state == "failed":
            return _("Failed")
        text = GLib.format_size(downloaded)
        if size:
            text = _("{done} of {total}").format(done=text, total=GLib.format_size(size))
        if state == "paused":
            return _("Paused · {}").format(text)
        if speed > 0:
            return f"{text} · {rate_text(speed)}"
        return text

    @Gtk.Template.Callback()
    def toggle_icon(self, obj, state):
        if state in RUNNING_STATES:
            return "media-playback-pause-symbolic"
        return "media-playback-start-symbolic"

    @Gtk.Template.Callback()
    def toggle_tooltip(self, obj, state):
        if state in RUNNING_STATES:
            return _("Pause")
        if state == "failed":
            return _("Retry")
        return _("Resume")

    @Gtk.Template.Callback()
    def remove_icon(self, obj, state):
        return "user-trash-symbolic" if state == "done" else "window-close-symbolic"

    @Gtk.Template.Callback()
    def remove_tooltip(self, obj, state):
        return _("Move to Trash") if state == "done" else _("Cancel Download")

    @Gtk.Template.Callback()
    def on_toggle_clicked(self, button):
        if self.model.state in RUNNING_STATES:
            self.downloads.pause(self.model)
        else:
            self.downloads.start(self.model)

    @Gtk.Template.Callback()
    def on_remove_clicked(self, button):
        item = self.model
        if item.state != "done":
            self.downloads.remove(item, delete_file=True)
            return
        file = Gio.File.new_for_path(item.path)
        file.trash_async(GLib.PRIORITY_DEFAULT, None, self.on_trashed, item)

    def on_trashed(self, file, result, item):
        try:
            file.trash_finish(result)
        except GLib.Error as error:
            if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
                Gio.Application.get_default().activate_action(
                    "show_toast", GLib.Variant("s", _("Could not move {} to the trash").format(item.title)))
                return
        self.downloads.remove(item, delete_file=False)
