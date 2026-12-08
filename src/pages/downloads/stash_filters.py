from gettext import gettext as _

from gi.repository import Adw, GObject, Gtk

DEFAULT_FILTERS = {
    "type": "",
    "genres": [],
    "tags": [],
    "year": "",
    "rating": "",
    "min_score": 0,
    "watched": "",
    "quality": "",
    "subtitles": False,
    "sort": "DateCreated",
    "ascending": False,
}

SORTS = (
    ("DateCreated", _("Date Added")),
    ("SortName", _("Name")),
    ("PremiereDate", _("Release Date")),
    ("CommunityRating", _("Rating")),
    ("Runtime", _("Runtime")),
    ("DatePlayed", _("Last Watched")),
    ("Random", _("Random")),
)

TYPES = (("", _("All")), ("Movie", _("Movies")), ("Series", _("Series")))
WATCHED = (("", _("Any")), ("IsUnplayed", _("Unwatched")), ("IsPlayed", _("Watched")))
QUALITY = (("", _("Any")), ("hd", _("HD")), ("4k", _("4K")))
SCORES = ((0, _("Any")), (5, "5+"), (6, "6+"), (7, "7+"), (8, "8+"), (9, "9+"))


def copy_filters(filters: dict) -> dict:
    return dict(filters, genres=list(filters["genres"]), tags=list(filters["tags"]))


def any_or(values: list) -> tuple:
    return (("", _("Any")),) + tuple((value, value) for value in values)


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/downloads/stash_filters.ui')
class StashFilters(Adw.Dialog):
    __gtype_name__ = "ChelseaStashFilters"

    filter_page = Gtk.Template.Child()

    __gsignals__ = {
        "applied": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(self, options: dict, filters: dict, **kwargs):
        super().__init__(**kwargs)
        self.options = options
        self.groups = []
        self.filters = {}
        self.build(filters)

    def build(self, filters: dict):
        for group in self.groups:
            self.filter_page.remove(group)
        self.filters = copy_filters(filters)

        sort_group = Adw.PreferencesGroup()
        sort_group.add(self.sort_row())

        show_group = Adw.PreferencesGroup(title=_("Show"))
        show_group.add(self.choice_row(_("Type"), TYPES, "type"))
        show_group.add(self.choice_row(_("Watched"), WATCHED, "watched"))
        show_group.add(self.choice_row(_("Quality"), QUALITY, "quality"))
        show_group.add(self.choice_row(_("Minimum Rating"), SCORES, "min_score"))
        subtitles = Adw.SwitchRow(title=_("Has Subtitles"), active=self.filters["subtitles"])
        subtitles.connect("notify::active", self.on_subtitles_changed)
        show_group.add(subtitles)

        details_group = Adw.PreferencesGroup(title=_("Details"))
        years = sorted((str(year) for year in self.options.get("Years") or []), reverse=True)
        ratings = sorted(self.options.get("OfficialRatings") or [])
        genres = sorted(self.options.get("Genres") or [], key=str.lower)
        tags = sorted(self.options.get("Tags") or [], key=str.lower)
        if years:
            details_group.add(self.choice_row(_("Year"), any_or(years), "year"))
        if ratings:
            details_group.add(self.choice_row(_("Age Rating"), any_or(ratings), "rating"))
        if genres:
            details_group.add(self.check_list(_("Genres"), genres, "genres"))
        if tags:
            details_group.add(self.check_list(_("Tags"), tags, "tags"))

        self.groups = [sort_group, show_group]
        if years or ratings or genres or tags:
            self.groups.append(details_group)
        for group in self.groups:
            self.filter_page.add(group)

    def choice_row(self, title: str, choices: tuple, key: str) -> Adw.ComboRow:
        values = [value for value, label in choices]
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([label for value, label in choices]))
        current = self.filters[key]
        row.set_selected(values.index(current) if current in values else 0)
        row.connect("notify::selected", self.on_choice_changed, key, values)
        return row

    def on_choice_changed(self, row, pspec, key: str, values: list):
        self.filters[key] = values[row.get_selected()]

    def on_subtitles_changed(self, row, pspec):
        self.filters["subtitles"] = row.get_active()

    def sort_row(self) -> Adw.ComboRow:
        row = self.choice_row(_("Sort By"), SORTS, "sort")
        button = Gtk.ToggleButton(active=self.filters["ascending"], valign=Gtk.Align.CENTER,
                                  css_classes=["flat"])
        self.update_sort_button(button)
        button.connect("toggled", self.on_sort_toggled)
        row.add_suffix(button)
        return row

    def on_sort_toggled(self, button):
        self.filters["ascending"] = button.get_active()
        self.update_sort_button(button)

    def update_sort_button(self, button):
        if button.get_active():
            button.set_icon_name("view-sort-ascending-symbolic")
            button.set_tooltip_text(_("Ascending"))
        else:
            button.set_icon_name("view-sort-descending-symbolic")
            button.set_tooltip_text(_("Descending"))

    def check_list(self, title: str, names: list, key: str) -> Adw.ExpanderRow:
        expander = Adw.ExpanderRow(title=title, subtitle_lines=1, use_markup=False)
        self.update_chosen_subtitle(expander, key)
        filled = False

        def on_expanded(row, pspec):
            nonlocal filled
            if filled or not row.get_expanded():
                return
            filled = True
            for name in names:
                check = Gtk.CheckButton(valign=Gtk.Align.CENTER, active=name in self.filters[key])
                check.connect("toggled", self.on_check_toggled, key, name, expander)
                item = Adw.ActionRow(title=name, use_markup=False)
                item.add_prefix(check)
                item.set_activatable_widget(check)
                expander.add_row(item)

        expander.connect("notify::expanded", on_expanded)
        return expander

    def on_check_toggled(self, check, key: str, name: str, expander):
        chosen = self.filters[key]
        if check.get_active() and name not in chosen:
            chosen.append(name)
        elif not check.get_active() and name in chosen:
            chosen.remove(name)
        self.update_chosen_subtitle(expander, key)

    def update_chosen_subtitle(self, expander, key: str):
        expander.set_subtitle(", ".join(self.filters[key]))

    @Gtk.Template.Callback()
    def on_reset_clicked(self, button):
        self.build(DEFAULT_FILTERS)

    @Gtk.Template.Callback()
    def on_apply_clicked(self, button):
        self.emit("applied", copy_filters(self.filters))
        self.close()
