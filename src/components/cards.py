from gi.repository import Gio, GLib, Gtk

from .card import Card


def same(item):
    return item


def open_meta(meta):
    if meta is not None:
        Gio.Application.get_default().activate_action(
            "show_meta", GLib.Variant("(ss)", (meta.type, meta.id)))


def card_factory(
    get_meta=same,
    poster_width: int = 185,
    on_remove=None,
    can_remove=None,
    remove_tooltip: str = "",
) -> Gtk.SignalListItemFactory:
    images = Gio.Application.get_default().images
    factory = Gtk.SignalListItemFactory()

    def on_setup(factory, list_item):
        kwargs = {"poster_width": poster_width}
        if remove_tooltip:
            kwargs["remove_tooltip"] = remove_tooltip
        card = Card(**kwargs)
        if on_remove is not None:
            card.connect("remove-clicked", lambda widget: on_remove(widget.item) if widget.item is not None else None)
        list_item.set_child(card)

    def on_bind(factory, list_item):
        card = list_item.get_child()
        item = list_item.get_item()
        meta = get_meta(item)
        card.item = item
        card.model = meta
        if on_remove is not None:
            card.removable = bool(can_remove(item)) if can_remove is not None else (item is not None)
        else:
            card.removable = False
        card.task = images.startThumbnail(meta, max_width=poster_width * 2) if meta is not None else None

    def on_unbind(factory, list_item):
        card = list_item.get_child()
        if card.model is not None:
            images.stopThumbnail(card.model, card.task)
        card.task = None
        card.item = None
        card.removable = False
        card.reset_remove_state()
        card.model = None

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    factory.connect("unbind", on_unbind)
    return factory
