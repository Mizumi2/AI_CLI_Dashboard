"""AI Agent Activity Dashboard — Phase 3 (interactive filtering).

Tails ``agent_activity.jsonl`` on a background thread and renders incoming
events into a Textual TUI. Adds a live filter bar and event-type hotkeys so the
operator can slice the action stream without rerunning anything.

Run side-by-side with ``log_generator.py``:

    Terminal 1>  venv\\Scripts\\python.exe log_generator.py
    Terminal 2>  venv\\Scripts\\python.exe dashboard.py

Inside the dashboard:
    /           focus the search bar (Esc to leave)
    a / e / t   show All  /  Errors only  /  Tool Calls only
    p           pause / resume ingest
    c           clear the visible action stream
    q           quit
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Footer, Header, Input, RichLog, Static
from textual.worker import get_current_worker


LOG_PATH = Path(__file__).with_name("agent_activity.jsonl")

EVENT_STYLES: dict[str, tuple[str, str]] = {
    # event_type -> (label-style, accent-style)
    "Thinking":    ("bold magenta",      "white"),
    "Tool Call":   ("bold bright_cyan",  "bright_white"),
    "Observation": ("bold green",        "white"),
    "Error":       ("bold red",          "bright_red"),
}

TOOL_CALL_RE = re.compile(r"^\s*([A-Za-z_]\w*)\((.*)\)\s*$")

PATH_HINTS = (".py", ".toml", ".json", ".md", ".jsonl", ".txt", ".yml", ".yaml")

# Filter modes for the event-type filter.
MODE_ALL = "All"
MODE_ERRORS = "Errors only"
MODE_TOOLS = "Tool Calls only"

MODE_STYLES: dict[str, str] = {
    MODE_ALL:    "bold bright_green",
    MODE_ERRORS: "bold bright_red",
    MODE_TOOLS:  "bold bright_cyan",
}


# ---------------------------------------------------------------------------
# App-level message
# ---------------------------------------------------------------------------


class LogEntry(Message):
    """A parsed JSON line emitted by the tail worker."""

    def __init__(self, entry: dict) -> None:
        super().__init__()
        self.entry = entry


# ---------------------------------------------------------------------------
# Resource model — driven by ingested events.
# ---------------------------------------------------------------------------


@dataclass
class ResourceState:
    started_at: float
    total_tokens: int = 0
    last_event_at: float | None = None
    event_counts: Counter = field(default_factory=Counter)
    cost_per_mtok: float = 9.00  # blended mock rate

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    @property
    def idle_for(self) -> float | None:
        if self.last_event_at is None:
            return None
        return time.monotonic() - self.last_event_at

    @property
    def cost_usd(self) -> float:
        return self.total_tokens / 1_000_000 * self.cost_per_mtok

    def ingest(self, entry: dict) -> None:
        tokens = int(entry.get("token_count") or 0)
        event_type = str(entry.get("event_type") or "Unknown")
        self.total_tokens += tokens
        self.event_counts[event_type] += 1
        self.last_event_at = time.monotonic()


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------


class FilterInput(Input):
    """Input that releases focus on Escape so app-level hotkeys work again."""

    BINDINGS = [("escape", "leave_search", "Leave search")]

    def action_leave_search(self) -> None:
        # Hand focus back to the screen so a/e/t/p/c/q fire on the App again.
        self.screen.set_focus(None)


class FilterBar(Horizontal):
    """A row containing the live-search input and a mode indicator."""

    def compose(self) -> ComposeResult:
        yield FilterInput(placeholder="Search messages…  (press '/' to focus)", id="filter-input")
        yield Static("Mode: All", id="filter-mode", classes="mode-pill")


class AgentActionStream(RichLog):
    """Scrolling log of parsed JSONL events, subject to the active filters."""

    def on_mount(self) -> None:
        self.border_title = "▎ Agent Action Stream"
        self.border_subtitle = "live · agent_activity.jsonl"
        banner = Text()
        banner.append("┄" * 6 + " session started " + "┄" * 6 + "\n", style="dim cyan")
        banner.append("Waiting for events…\n", style="italic dim white")
        self.write(banner)

    def render_entry(self, entry: dict) -> None:
        ts_str = _format_timestamp(entry.get("timestamp"))
        event_type = str(entry.get("event_type") or "Unknown")
        message = str(entry.get("message") or "")
        tokens = entry.get("token_count")

        label_style, accent_style = EVENT_STYLES.get(
            event_type, ("bold white", "white")
        )

        line = Text()
        line.append(f"[{ts_str}] ", style="dim white")
        line.append(f"{event_type:<11s} ", style=label_style)
        line.append(message, style=accent_style)
        if isinstance(tokens, (int, float)):
            line.append(f"  ·  +{int(tokens)} tok", style="dim yellow")
        self.write(line)

    def show_empty_filter_message(self, mode: str, search: str) -> None:
        msg = Text()
        msg.append("\n  No entries match the current filter.\n", style="italic dim white")
        msg.append(f"  mode = ", style="dim white")
        msg.append(mode, style=MODE_STYLES.get(mode, "white"))
        if search:
            msg.append("   search = ", style="dim white")
            msg.append(repr(search), style="bold yellow")
        msg.append("\n", style="dim white")
        self.write(msg)


class ResourceMonitor(Static):
    """Token totals, cost estimate, timing — counts ALL ingested events."""

    def on_mount(self) -> None:
        self.border_title = "▎ Resource Monitor"
        self.border_subtitle = "tokens · cost · time"

    def render_state(self, state: ResourceState) -> None:
        elapsed = state.elapsed
        mins, secs = divmod(int(elapsed), 60)
        hours, mins = divmod(mins, 60)

        if state.idle_for is None:
            idle_text = Text("  no events yet\n", style="dim white")
        else:
            idle_text = Text(
                f"  last event {state.idle_for:>4.1f}s ago\n",
                style="dim white",
            )

        body = Text()
        body.append("\n  TOKENS\n", style="dim cyan")
        body.append(f"  {state.total_tokens:>9,}", style="bold bright_white")
        body.append("  total\n", style="dim white")

        body.append("\n  COST (est.)\n", style="dim cyan")
        body.append(f"  ${state.cost_usd:>8,.4f}\n", style="bold yellow")

        body.append("\n  ELAPSED\n", style="dim cyan")
        body.append(
            f"  {hours:02d}:{mins:02d}:{secs:02d}\n",
            style="bold bright_green",
        )
        body.append_text(idle_text)

        body.append("\n  EVENTS\n", style="dim cyan")
        if not state.event_counts:
            body.append("  —\n", style="dim white")
        else:
            for event_type, count in state.event_counts.most_common():
                label_style, _ = EVENT_STYLES.get(event_type, ("white", "white"))
                body.append(f"  {count:>4d}  ", style="bold bright_white")
                body.append(f"{event_type}\n", style=label_style)

        self.update(body)


class ActiveContext(Static):
    """Derives active files and tools from the most recent log entries."""

    def on_mount(self) -> None:
        self.border_title = "▎ Active Context"
        self.border_subtitle = "files · tools"
        self.update(Text("\n  Waiting for events…\n", style="italic dim white"))

    def refresh_from_entries(self, entries: Iterable[dict]) -> None:
        recent = list(entries)
        files: list[str] = []
        tools: list[str] = []
        seen_files: set[str] = set()
        seen_tools: set[str] = set()

        for entry in reversed(recent):
            if entry.get("event_type") != "Tool Call":
                continue
            message = str(entry.get("message") or "")
            match = TOOL_CALL_RE.match(message)
            if not match:
                continue
            name, arg = match.group(1), match.group(2).strip()
            if name not in seen_tools:
                seen_tools.add(name)
                tools.append(name)
            for candidate in re.split(r"[,\s]+", arg):
                candidate = candidate.strip().strip("'\"")
                if not candidate:
                    continue
                if "/" in candidate or candidate.endswith(PATH_HINTS):
                    candidate = candidate.split(":", 1)[0]
                    if candidate not in seen_files:
                        seen_files.add(candidate)
                        files.append(candidate)
                    break

        body = Text()
        body.append("\n  FILES IN FOCUS\n", style="dim cyan")
        if not files:
            body.append("    —\n", style="dim white")
        else:
            for path in files[:5]:
                body.append("    ● ", style="bright_green")
                body.append(path + "\n", style="white")

        body.append("\n  TOOLS RECENTLY USED\n", style="dim cyan")
        if not tools:
            body.append("    —\n", style="dim white")
        else:
            for tool in tools[:6]:
                body.append("    ▸ ", style="bright_magenta")
                body.append(tool + "\n", style="white")

        self.update(body)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _format_timestamp(value: object) -> str:
    if isinstance(value, str):
        try:
            iso = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            return dt.astimezone().strftime("%H:%M:%S")
        except ValueError:
            pass
    return datetime.now().strftime("%H:%M:%S")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------


class DashboardApp(App):
    CSS = """
    Screen {
        background: #0b1020;
        color: #e6f1ff;
        layout: vertical;
    }
    Header { background: #0b1020; color: #7dd3fc; text-style: bold; }
    Footer { background: #0b1020; color: #94a3b8; }

    FilterBar {
        height: 3;
        padding: 0 1;
        background: #0b1020;
    }
    FilterInput {
        width: 1fr;
        background: #0f172a;
        color: #e6f1ff;
        border: round #1e88e5;
    }
    FilterInput:focus {
        border: round #fbbf24;
    }
    #filter-mode {
        width: 28;
        content-align: center middle;
        background: #0f172a;
        color: #e6f1ff;
        border: round #a78bfa;
        margin-left: 1;
    }

    #body   { height: 1fr; padding: 0 1 1 1; }
    #left   { width: 2fr; margin-right: 1; }
    #right  { width: 1fr; }

    AgentActionStream {
        height: 1fr;
        background: #0f172a;
        color: #e6f1ff;
        border: round #1e88e5;
        padding: 0 1;
        scrollbar-color: #1e88e5 #0b1020;
        scrollbar-background: #0b1020;
    }
    ResourceMonitor {
        height: 2fr;
        background: #0f172a;
        color: #e6f1ff;
        border: round #22d3ee;
        padding: 0 1;
        margin-bottom: 1;
    }
    ActiveContext {
        height: 3fr;
        background: #0f172a;
        color: #e6f1ff;
        border: round #a78bfa;
        padding: 0 1;
    }
    """

    BINDINGS = [
        ("q", "quit", "Quit"),
        ("slash", "focus_filter", "Search"),
        ("a", "filter_all", "All"),
        ("e", "filter_errors", "Errors"),
        ("t", "filter_tools", "Tool Calls"),
        ("p", "toggle_pause", "Pause"),
        ("c", "clear_log", "Clear"),
    ]

    TITLE = "AI Agent CLI Dashboard"

    # Suppress Textual's default first-focusable auto-focus; we want hotkeys
    # to work on first keypress instead of typing into the FilterInput.
    AUTO_FOCUS = ""

    # init=False so the watchers don't fire before compose() builds the DOM.
    paused: reactive[bool] = reactive(False, init=False)
    event_filter: reactive[str] = reactive(MODE_ALL, init=False)
    filter_text: reactive[str] = reactive("", init=False)

    def __init__(self) -> None:
        super().__init__()
        self.resource_state = ResourceState(started_at=time.monotonic())
        # Bumped from 200 → 2000 so re-renders after filter changes have
        # meaningful history to draw from.
        self.recent_entries: deque[dict] = deque(maxlen=2000)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield FilterBar(id="filter-bar")
        with Horizontal(id="body"):
            with Vertical(id="left"):
                yield AgentActionStream(
                    id="stream",
                    highlight=False,
                    markup=False,
                    wrap=True,
                    auto_scroll=True,
                )
            with Vertical(id="right"):
                yield ResourceMonitor(id="resources")
                yield ActiveContext(id="context")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(ResourceMonitor).render_state(self.resource_state)
        self._refresh_mode_pill()
        self._refresh_subtitle()
        # Don't auto-focus the search bar — hotkeys should work on first keystroke.
        self.set_focus(None)
        self.set_interval(1.0, self._heartbeat)
        self.set_interval(2.0, self._refresh_active_context)
        self._tail_log()

    # ---- filtering -------------------------------------------------------

    def _matches_filter(self, entry: dict) -> bool:
        event_type = str(entry.get("event_type") or "")
        if self.event_filter == MODE_ERRORS and event_type != "Error":
            return False
        if self.event_filter == MODE_TOOLS and event_type != "Tool Call":
            return False
        if self.filter_text:
            needle = self.filter_text.lower()
            haystack = f"{event_type} {entry.get('message') or ''}".lower()
            if needle not in haystack:
                return False
        return True

    def _rerender_stream(self) -> None:
        stream = self.query_one(AgentActionStream)
        stream.clear()
        any_visible = False
        for entry in self.recent_entries:
            if self._matches_filter(entry):
                stream.render_entry(entry)
                any_visible = True
        if not any_visible and (self.event_filter != MODE_ALL or self.filter_text):
            stream.show_empty_filter_message(self.event_filter, self.filter_text)

    def _refresh_mode_pill(self) -> None:
        pill = self.query_one("#filter-mode", Static)
        label = Text()
        label.append("Mode: ", style="dim white")
        label.append(self.event_filter, style=MODE_STYLES.get(self.event_filter, "white"))
        pill.update(label)

    def _refresh_subtitle(self) -> None:
        bits = [f"Phase 3 · tailing {LOG_PATH.name}", self.event_filter]
        if self.filter_text:
            bits.append(f"search='{self.filter_text}'")
        if self.paused:
            bits.append("PAUSED")
        self.sub_title = "  ·  ".join(bits)

    # ---- background worker (thread) --------------------------------------

    @work(thread=True, exclusive=True, name="log-tailer")
    def _tail_log(self) -> None:
        worker = get_current_worker()
        position = 0

        while not worker.is_cancelled:
            try:
                if not LOG_PATH.exists():
                    time.sleep(0.3)
                    continue

                size = LOG_PATH.stat().st_size
                if size < position:
                    position = 0  # truncated/rotated
                if size > position:
                    with LOG_PATH.open("r", encoding="utf-8") as f:
                        f.seek(position)
                        while True:
                            line = f.readline()
                            if not line:
                                break
                            if not line.endswith("\n"):
                                break  # partial line
                            position = f.tell()
                            stripped = line.strip()
                            if not stripped:
                                continue
                            try:
                                entry = json.loads(stripped)
                            except json.JSONDecodeError:
                                continue
                            self.post_message(LogEntry(entry))
                time.sleep(0.15)
            except Exception:
                time.sleep(0.5)

    # ---- message handler (main thread) -----------------------------------

    def on_log_entry(self, message: LogEntry) -> None:
        if self.paused:
            return
        entry = message.entry
        self.recent_entries.append(entry)
        # Resource Monitor reflects ALL traffic — filters only affect Panel A.
        self.resource_state.ingest(entry)
        self.query_one(ResourceMonitor).render_state(self.resource_state)
        if self._matches_filter(entry):
            self.query_one(AgentActionStream).render_entry(entry)

    # ---- live-search input ------------------------------------------------

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "filter-input":
            return
        self.filter_text = event.value.strip()
        self._refresh_subtitle()
        self._rerender_stream()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        # Enter in the search bar → blur back to the body so hotkeys work.
        if event.input.id == "filter-input":
            self.set_focus(None)

    # ---- watchers ---------------------------------------------------------

    def watch_event_filter(self, _old: str, _new: str) -> None:
        if not self.is_mounted:
            return
        self._refresh_mode_pill()
        self._refresh_subtitle()
        self._rerender_stream()

    # ---- periodic UI refresh ---------------------------------------------

    def _heartbeat(self) -> None:
        self.query_one(ResourceMonitor).render_state(self.resource_state)

    def _refresh_active_context(self) -> None:
        self.query_one(ActiveContext).refresh_from_entries(self.recent_entries)

    # ---- actions ---------------------------------------------------------

    def action_clear_log(self) -> None:
        self.query_one(AgentActionStream).clear()

    def action_toggle_pause(self) -> None:
        self.paused = not self.paused
        self._refresh_subtitle()

    def action_focus_filter(self) -> None:
        self.query_one(FilterInput).focus()

    def action_filter_all(self) -> None:
        self.event_filter = MODE_ALL

    def action_filter_errors(self) -> None:
        # Toggle: pressing 'e' again returns to All.
        self.event_filter = MODE_ALL if self.event_filter == MODE_ERRORS else MODE_ERRORS

    def action_filter_tools(self) -> None:
        self.event_filter = MODE_ALL if self.event_filter == MODE_TOOLS else MODE_TOOLS


def main() -> None:
    DashboardApp().run()


if __name__ == "__main__":
    main()
