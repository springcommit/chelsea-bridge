import os

from gi.repository import Adw

from ..integrations import models
from .link_dialog import LinkDialog
from .magnet_dialog import MagnetDialog


def build_link_playback(link, file=None) -> tuple[models.Meta, models.Stream]:
    name = link.name or link.url
    if file is not None:
        name = os.path.basename(file.path)
    meta = models.Meta()
    meta.update_data(id=link.url, type="other", name=name)
    stream = models.Stream(name=name)
    if link.kind == "magnet":
        stream.update_data(info_hash=link.info_hash, trackers=link.trackers,
                           file_index=file.index if file is not None else -1,
                           filename=os.path.basename(file.path) if file is not None else "")
    else:
        stream.url = link.url
    return meta, stream


def dialog_for(link, on_play=None) -> Adw.Dialog:
    dialog = MagnetDialog(link) if link.kind == "magnet" else LinkDialog(link)
    if on_play is not None:
        dialog.connect("play-requested", on_play)
    return dialog
