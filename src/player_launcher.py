from gi.repository import Gio


def _window(app):
    return app.get_active_window() or app.window


def play_stream(app, meta, video, video_id: str, stream, from_start: bool = False):
    from .pages.player import PlayerPage
    _window(app).push_page(PlayerPage(meta, video, video_id, stream, from_start=from_start))


def play_link(app, link, file=None):
    from .components.link_opener import build_link_playback
    meta, stream = build_link_playback(link, file)
    play_stream(app, meta, None, link.url, stream)


def play_local(app, path: str, title: str):
    from .integrations import models
    meta = models.Meta()
    meta.update_data(id=Gio.File.new_for_path(path).get_uri(), type="other", name=title)
    stream = models.Stream(name=title, url=path)
    play_stream(app, meta, None, meta.id, stream)


def open_link_dialog(app, link):
    from .components.link_opener import dialog_for
    dialog = dialog_for(link, on_play=lambda _dialog, item, file: play_link(app, item, file))
    dialog.present(_window(app))
