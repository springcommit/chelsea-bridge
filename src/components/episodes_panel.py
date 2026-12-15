from gettext import gettext as _

from gi.repository import Adw, Gio, Gtk

from ..integrations import models
from .episode_row import EpisodeRow, THUMBNAIL_HEIGHT
from .streams_view import StreamsView


def streams_page(meta: models.Meta, video: models.Video | None, root: bool,
                 integration=None, on_play=None) -> Adw.NavigationPage:
    title = (video.title or _("Episode {}").format(video.episode)) if video is not None else _("Streams")
    header = Adw.HeaderBar(show_back_button=not root)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(header)
    toolbar.set_content(StreamsView(meta, video, integration=integration, on_play=on_play))
    return Adw.NavigationPage(title=title, tag="streams", child=toolbar)


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/components/episodes_panel.ui')
class EpisodesPanel(Adw.Bin):
    __gtype_name__ = "ChelseaEpisodesPanel"

    nav = Gtk.Template.Child()
    episodes_page = Gtk.Template.Child()
    season_dropdown = Gtk.Template.Child()
    episodes_stack = Gtk.Template.Child()
    episodes_scroller = Gtk.Template.Child()
    episode_list = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.app = Gio.Application.get_default()
        self.images = self.app.images
        self.integration = self.app.media.primary
        self.meta = None
        self.seasons = []
        self.episodes_by_season = {}
        self.syncing_seasons = False
        self.on_play = None
        self.store = Gio.ListStore(item_type=models.Video)
        self.episode_list.set_model(Gtk.NoSelection(model=self.store))

    def set_meta(self, meta: models.Meta, integration=None, on_play=None,
                 current_video: models.Video | None = None):
        self.meta = meta
        self.integration = integration or self.app.media.for_meta(meta.id)
        self.on_play = on_play
        if meta.is_series:
            self.fill_seasons(current_video=current_video)
            self.nav.replace([self.episodes_page])
        else:
            self.nav.replace([streams_page(meta, None, root=True, integration=self.integration,
                                           on_play=self.on_play)])

    def fill_seasons(self, current_video: models.Video | None = None):
        by_season = {}
        for video in self.meta.videos:
            by_season.setdefault(video.season, []).append(video)
        self.episodes_by_season = by_season
        self.seasons = sorted(by_season, key=lambda season: (season == 0, season))
        labels = [_("Specials") if season == 0 else _("Season {}").format(season) for season in self.seasons]

        current = current_video
        if current is None:
            item = self.integration.libraryItem(self.meta.id)
            current = self.integration.getModel('Video', item.video_id) if item and item.video_id else None
        season = current.season if current is not None else (self.seasons[0] if self.seasons else 0)
        selected = self.seasons.index(season) if season in self.seasons else 0

        self.syncing_seasons = True
        try:
            self.season_dropdown.set_model(Gtk.StringList.new(labels))
            self.season_dropdown.set_visible(len(self.seasons) > 1)
            self.season_dropdown.set_selected(selected)
        finally:
            self.syncing_seasons = False
        self.fill_episodes()

    def fill_episodes(self):
        index = self.season_dropdown.get_selected()
        if not (0 <= index < len(self.seasons)):
            self.store.remove_all()
            self.episodes_stack.set_visible_child_name("empty")
            return
        season = self.seasons[index]
        episodes = self.episodes_by_season.get(season, ())
        self.store.splice(0, self.store.get_n_items(), episodes)
        self.episodes_scroller.get_vadjustment().set_value(0)
        self.episodes_stack.set_visible_child_name("list" if episodes else "empty")

    def show_episodes(self, current_video: models.Video | None = None):
        if self.meta is None or not self.meta.is_series:
            return
        self.nav.pop_to_tag("episodes")
        if current_video is not None and current_video.season in self.seasons:
            index = self.seasons.index(current_video.season)
            if self.season_dropdown.get_selected() != index:
                self.season_dropdown.set_selected(index)

    def show_streams(self, video: models.Video | None):
        if self.meta is None or not self.meta.is_series:
            return
        self.nav.pop_to_tag("episodes")
        if video is not None:
            self.nav.push(streams_page(self.meta, video, root=False, integration=self.integration,
                                       on_play=self.on_play))

    @Gtk.Template.Callback()
    def on_season_changed(self, dropdown, pspec):
        if self.meta is not None and not self.syncing_seasons:
            self.fill_episodes()

    @Gtk.Template.Callback()
    def on_setup(self, factory, list_item):
        list_item.set_activatable(True)
        list_item.set_child(EpisodeRow())

    @Gtk.Template.Callback()
    def on_bind(self, factory, list_item):
        row = list_item.get_child()
        video = list_item.get_item()
        row.video = video
        row.task = (
            self.images.startThumbnail(video, "thumbnail", "paintable", max_height=THUMBNAIL_HEIGHT * 2)
            if video is not None else None
        )

    @Gtk.Template.Callback()
    def on_unbind(self, factory, list_item):
        row = list_item.get_child()
        if row.video is not None:
            self.images.stopThumbnail(row.video, row.task)
        row.task = None
        row.video = None

    @Gtk.Template.Callback()
    def on_activate(self, listview, position):
        self.show_streams(self.store.get_item(position))
