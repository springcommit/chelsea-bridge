import asyncio
from gettext import gettext as _

import httpx
from gi.repository import Adw, GLib, Gtk

from ...core.http import shared_client

PARENTS_GUIDE_URL = "https://api.tiffara.com/titles/{}/parentsGuide"
TIMEOUT_S = 10
CATEGORIES = {
    "SEXUAL_CONTENT": _("Nudity"),
    "VIOLENCE": _("Violence"),
    "PROFANITY": _("Profanity"),
    "ALCOHOL_DRUGS": _("Alcohol & Drugs"),
    "FRIGHTENING_INTENSE_SCENES": _("Frightening Scenes"),
}
SEVERITIES = {
    "severe": _("Severe"),
    "moderate": _("Moderate"),
    "mild": _("Mild"),
}
SEVERITY_ORDER = ["severe", "moderate", "mild"]


def most_voted_severity(breakdowns: list) -> str:
    votes = {item.get("severityLevel", "").lower(): item.get("voteCount", 0) for item in breakdowns}
    none_votes = votes.pop("none", 0)
    if not votes:
        return ""
    severity = max(votes, key=votes.get)
    return severity if votes[severity] > none_votes else ""


async def content_warnings(imdb_id: str) -> list[tuple[str, str]]:
    if not imdb_id.startswith("tt"):
        return []
    try:
        client = shared_client()
        response = await client.get(
            PARENTS_GUIDE_URL.format(imdb_id),
            headers={"Accept": "application/json"},
            timeout=TIMEOUT_S,
        )
        response.raise_for_status()
        categories = response.json().get("parentsGuide") or []
    except (httpx.HTTPError, ValueError) as error:
        print(f"player: no parents guide for {imdb_id}: {error}")
        return []
    warnings = []
    for category in categories:
        name = CATEGORIES.get(category.get("category", ""))
        severity = most_voted_severity(category.get("severityBreakdowns") or [])
        if name and severity in SEVERITIES:
            warnings.append((severity, name))
    warnings.sort(key=lambda warning: SEVERITY_ORDER.index(warning[0]))
    return [(name, SEVERITIES[severity]) for severity, name in warnings]


SHOW_S = 5
ROW_STEP_S = 0.08
ROW_HIDE_STEP_S = 0.06


def row_markup(name: str, severity: str) -> str:
    name = GLib.markup_escape_text(name)
    severity = GLib.markup_escape_text(severity)
    return f'<span weight="600">{name}</span><span alpha="70%"> – </span>{severity}'


async def animate(widget, target, start: float, end: float, duration_ms: int):
    finished = asyncio.get_running_loop().create_future()

    def on_done(animation):
        if not finished.done():
            finished.set_result(None)

    animation = Adw.TimedAnimation.new(widget, start, end, duration_ms, target)
    animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
    animation.connect("done", on_done)
    animation.play()
    await finished


def fade(widget, start: float, end: float, duration_ms: int):
    return animate(widget, Adw.PropertyAnimationTarget.new(widget, "opacity"), start, end, duration_ms)


@Gtk.Template(resource_path='/io/github/riyaniii/Chelsea/pages/player/advisory.ui')
class AdvisoryOverlay(Gtk.Box):
    __gtype_name__ = "ChelseaAdvisoryOverlay"

    line = Gtk.Template.Child()
    rows = Gtk.Template.Child()

    def set_line_height(self, height: float):
        self.line.set_size_request(-1, round(height))

    def grow_line(self, start: float, end: float, duration_ms: int):
        target = Adw.CallbackAnimationTarget.new(self.set_line_height)
        return animate(self.line, target, start, end, duration_ms)

    async def show_warnings(self, warnings: list[tuple[str, str]]):
        if not warnings:
            return
        labels = []
        for name, severity in warnings:
            label = Gtk.Label(use_markup=True, xalign=0.0, opacity=0)
            label.set_markup(row_markup(name, severity))
            self.rows.append(label)
            labels.append(label)
        height = self.rows.measure(Gtk.Orientation.VERTICAL, -1).natural
        try:
            await fade(self, 0, 1, 300)
            await self.grow_line(0, height, 400)
            for label in labels:
                await asyncio.sleep(ROW_STEP_S)
                await fade(label, 0, 1, 200)

            await asyncio.sleep(SHOW_S)

            for label in reversed(labels):
                await asyncio.sleep(ROW_HIDE_STEP_S)
                await fade(label, 1, 0, 150)
            await self.grow_line(height, 0, 300)
            await fade(self, 1, 0, 200)
        finally:
            self.set_opacity(0)
            self.set_line_height(0)
            for label in labels:
                if label.get_parent() is self.rows:
                    self.rows.remove(label)
