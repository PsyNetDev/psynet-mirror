"""Textual browser for ``data/deployment-events.jsonl``.

Uses Textual instead of a hand-rolled Rich Live + raw-TTY loop so arrow keys,
layout, and key legends behave reliably across terminals.
"""

from __future__ import annotations

from typing import Iterable, Optional

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Header, Label, ListItem, ListView, Static

from psynet.deployment_events import (
    event_subject,
    filter_deployment_events,
)


def _event_label(event: dict) -> str:
    when = str(event.get("at", ""))
    name = str(event.get("event", ""))
    subject = event_subject(event)
    if subject:
        return f"{when}  {name}  {subject}"
    return f"{when}  {name}"


def _event_detail_text(event: dict) -> str:
    """Return every detail of ``event`` that its row doesn't already show."""
    lines = []
    if event.get("event") == "comment":
        lines.append(str(event.get("text", "")))
    argv = event.get("argv")
    for label, value in (
        ("Author", event.get("author")),
        ("Comment", event.get("comment")),
        ("Error", event.get("error")),
        ("Command", " ".join(str(part) for part in argv) if argv else None),
    ):
        if value:
            lines.append(f"{label}: {value}")
    for key in (
        "deployment_id",
        "path",
        "reason",
        "snapshot",
        "sequence",
        "sequences",
        "set_aside_as",
    ):
        value = event.get(key)
        if value is not None and value != "":
            lines.append(f"{key}: {value}")
    return "\n".join(lines) if lines else "(no details)"


_HELP_TEXT = """\
Keys
----
↑/↓ or j/k  move selection
a           show all event types
f           failures only
c           comments / events with --comment
s           succeeded / stopped only
0           all command families
1 deploy  2 sandbox  3 export  4 destroy  5 snapshot  6 comment
q           quit

Filters combine: type AND command."""

_NO_MATCH_TEXT = """\
No events match the current filters.
Press a / f / c / s for type, or 0–6 for command family."""


class EventListItem(ListItem):
    """One selectable row in the event list."""

    def __init__(self, event: dict) -> None:
        super().__init__()
        self.event = event

    def compose(self) -> ComposeResult:
        name = str(self.event.get("event", ""))
        classes = ""
        if name == "comment" or self.event.get("comment"):
            classes = "comment"
        elif name.endswith(".failed"):
            classes = "failed"
        elif name.endswith(".succeeded") or name.endswith(".stopped"):
            classes = "ok"
        yield Label(_event_label(self.event), classes=classes, markup=False)


class DeploymentHistoryApp(App[None]):
    """Interactive deployment-history browser.

    Event text comes from users, commands and error messages, so widgets show
    it with ``markup=False``: Textual would otherwise read ``[...]`` as markup,
    and drop it or fail.
    """

    CSS = """
    Screen {
        layout: vertical;
    }
    #filters {
        height: 3;
        padding: 0 1;
        background: $surface;
        color: $text;
    }
    #filters Label {
        width: 1fr;
    }
    #body {
        height: 1fr;
    }
    #events {
        width: 3fr;
        border: solid $accent;
    }
    #detail-pane {
        width: 2fr;
        border: solid $secondary;
        padding: 0 1;
    }
    #detail-title {
        text-style: bold;
        padding: 1 0 0 0;
    }
    ListItem {
        padding: 0 1;
        height: 1;
    }
    ListItem.-highlight {
        background: $accent;
    }
    .comment {
        color: magenta;
        text-style: bold;
    }
    .failed {
        color: red;
        text-style: bold;
    }
    .ok {
        color: green;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit", show=True),
        Binding("question_mark", "help", "Help", key_display="?"),
        Binding("a", "type_all", "All", show=True),
        Binding("f", "type_failures", "Failures", show=True),
        Binding("c", "type_comments", "Comments", show=True),
        Binding("s", "type_succeeded", "Succeeded", show=True),
        Binding("0", "command_all", "All cmds", show=True),
        Binding("1", "command_deploy", "Deploy", show=True),
        Binding("2", "command_sandbox", "Sandbox", show=True),
        Binding("3", "command_export", "Export", show=True),
        Binding("4", "command_destroy", "Destroy", show=True),
        Binding("5", "command_snapshot", "Snapshot", show=True),
        Binding("6", "command_comment", "Comment cmds", show=True),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("g", "cursor_top", "Top", show=False),
        Binding("G", "cursor_bottom", "Bottom", show=False),
    ]

    def __init__(
        self, events: Iterable[dict], *, title: str = "Deployment history"
    ) -> None:
        super().__init__()
        self.title = title
        self._all_events = list(events)
        self.type_filter = "all"
        self.command_filter = "all"
        self._help_visible = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="filters"):
            yield Label(id="filter-status")
        with Horizontal(id="body"):
            yield ListView(id="events")
            with Vertical(id="detail-pane"):
                yield Label("Detail", id="detail-title")
                yield VerticalScroll(Static(id="detail", markup=False))
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh_list()

    def _visible_events(self) -> list[dict]:
        return filter_deployment_events(
            self._all_events,
            type_filter=self.type_filter,
            command_filter=self.command_filter,
        )

    async def _refresh_list(self) -> None:
        """Show the events that match the filters and select the latest."""
        events_view = self.query_one("#events", ListView)
        rows = self._visible_events()
        # Both calls finish later unless awaited, and until then the selection
        # points at a row of the previous list.
        await events_view.clear()
        await events_view.extend(
            [EventListItem(event) for event in rows]
            or [ListItem(Label("(no matching events)"))]
        )
        events_view.index = len(rows) - 1 if rows else None
        self._refresh_text()

    def _refresh_text(self) -> None:
        """Update the filter status and the detail pane from the current state."""
        help_hint = "" if self._help_visible else "  |  ? help"
        self.query_one("#filter-status", Label).update(
            f"Type: {self.type_filter}   Command: {self.command_filter}   "
            f"Showing {len(self._visible_events())}/{len(self._all_events)}{help_hint}"
        )
        event = self._selected_event()
        if self._help_visible:
            text = _HELP_TEXT
        elif event is not None:
            text = _event_detail_text(event)
        else:
            text = _NO_MATCH_TEXT
        self.query_one("#detail", Static).update(text)

    def _selected_event(self) -> Optional[dict]:
        events_view = self.query_one("#events", ListView)
        highlighted = events_view.highlighted_child
        if isinstance(highlighted, EventListItem):
            return highlighted.event
        return None

    def on_list_view_highlighted(self) -> None:
        self._help_visible = False
        self._refresh_text()

    async def action_type_all(self) -> None:
        self.type_filter = "all"
        await self._apply_filters()

    async def action_type_failures(self) -> None:
        self.type_filter = "failures"
        await self._apply_filters()

    async def action_type_comments(self) -> None:
        self.type_filter = "comments"
        await self._apply_filters()

    async def action_type_succeeded(self) -> None:
        self.type_filter = "succeeded"
        await self._apply_filters()

    async def action_command_all(self) -> None:
        self.command_filter = "all"
        await self._apply_filters()

    async def action_command_deploy(self) -> None:
        self.command_filter = "deploy"
        await self._apply_filters()

    async def action_command_sandbox(self) -> None:
        self.command_filter = "sandbox"
        await self._apply_filters()

    async def action_command_export(self) -> None:
        self.command_filter = "export"
        await self._apply_filters()

    async def action_command_destroy(self) -> None:
        self.command_filter = "destroy"
        await self._apply_filters()

    async def action_command_snapshot(self) -> None:
        self.command_filter = "snapshot"
        await self._apply_filters()

    async def action_command_comment(self) -> None:
        self.command_filter = "comment"
        await self._apply_filters()

    async def _apply_filters(self) -> None:
        self._help_visible = False
        await self._refresh_list()

    def action_help(self) -> None:
        self._help_visible = not self._help_visible
        self._refresh_text()

    def action_cursor_up(self) -> None:
        self.query_one("#events", ListView).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#events", ListView).action_cursor_down()

    def action_cursor_top(self) -> None:
        events_view = self.query_one("#events", ListView)
        if len(events_view):
            events_view.index = 0

    def action_cursor_bottom(self) -> None:
        events_view = self.query_one("#events", ListView)
        if len(events_view):
            events_view.index = len(events_view) - 1


def run_deployment_history_app(
    events: Iterable[dict], *, title: str = "Deployment history"
) -> None:
    """Run the Textual deployment-history browser."""
    DeploymentHistoryApp(events, title=title).run()
