from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .stash import StashPage
from .downloading import DownloadingPage


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/downloads/page.ui')
class DownloadsPage(Adw.BreakpointBin):
    __gtype_name__ = "ChelseaDownloadsPage"

    active_downloads = GObject.Property(type=int, default=0)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.downloads = Gio.Application.get_default().downloads
        self.downloads.bind_property("active", self, "active-downloads", GObject.BindingFlags.SYNC_CREATE)

    @Gtk.Template.Callback()
    def on_open_folder_clicked(self, button):
        folder = self.downloads.folder()
        folder.mkdir(parents=True, exist_ok=True)
        file = Gio.File.new_for_path(str(folder))

        def done(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                print(f"downloads: could not open {file.get_path()}: {error.message}")

        Gtk.FileLauncher(file=file).launch(self.get_root(), None, done)
