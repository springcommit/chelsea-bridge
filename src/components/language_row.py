from gettext import gettext as _

from gi.repository import Gtk

from ..core.languages import LANGUAGES, language_index


def setup_language_row(row, settings, key: str):
    names = [_("Automatic")] + [name for name, codes in LANGUAGES]
    row.set_model(Gtk.StringList.new(names))
    row.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
    row.set_enable_search(True)
    row.set_selected(language_index(settings.get_string(key)))
    row.connect("notify::selected", on_language_selected, settings, key)


def on_language_selected(row, pspec, settings, key: str):
    index = row.get_selected()
    codes = LANGUAGES[index - 1][1] if index > 0 else ""
    settings.set_string(key, codes)
