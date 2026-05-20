# Agent Activity Dashboard

> A high-signal, noise-reducing TUI for AI Agent observability. Tail your agent's
> JSONL trace, watch the reasoning stream in real time, and slice it live with
> per-event-type filters and substring search — all without leaving the terminal.

![Demo](demo.gif)

---

## The Problem

Modern LLM agents run long, branching tool-calling loops. A single task can emit
hundreds of `think → tool → observe` cycles, with token counts, latencies,
errors, and file-system side effects interleaved across one wall of `stdout`.

The standard shell is a write-only stream. It cannot:

- separate **thinking** from **tool calls** from **errors** at a glance,
- filter to "only the errors in the last 200 events" without re-running anything,
- aggregate **token usage** and **cost** without a second pipeline,
- decouple the agent process from the surface that displays it.

For a multi-agent system or any non-trivial tool-calling loop, the
signal-to-noise ratio of raw `stdout` collapses fast. Operators lose situational
awareness the moment the log scrolls past one screen.

## The Solution

This dashboard treats the agent's trace as **structured event data**, not text.
The agent (or any producer) appends one JSON object per line to a `.jsonl` file.
A separate Textual TUI tails that file on a background thread and renders a
three-panel cockpit:

- a colour-coded, scrollable **Action Stream**,
- a live **Resource Monitor** (tokens, blended cost estimate, elapsed/idle
  timers, per-event tallies),
- an **Active Context** panel that derives currently-touched files and tools
  directly from the recent stream.

A live filter bar and event-type hotkeys let the operator collapse the stream to
just what matters — **errors only**, **tool calls only**, or anything matching a
substring — without restarting the agent or losing history.

---

## Core Features

- **Interactive filtering.** A live-search `Input` widget and three hotkeys
  (`e` errors-only, `t` tool-calls-only, `a` show all) re-render Panel A
  against a 2 000-entry rolling buffer. Filter changes are instantaneous and
  applied to both replayed history and incoming events.
- **Non-blocking, asynchronous UI.** The file tail runs on a Textual
  `@work(thread=True)` worker and never touches a widget directly; it posts
  typed messages back to the UI thread. The render loop stays at 60 fps even
  while the producer appends.
- **Decoupled JSONL architecture.** The producer and the dashboard share
  nothing but a file path. Any agent runtime — Python, Node, a remote process,
  a CI job streaming via `tee` — can write the schema and the dashboard will
  tail it. Truncation, rotation, and partial lines are all handled.
- **Real-data resource accounting.** Token totals, blended cost estimates, and
  event-type tallies are sourced from the JSONL stream, not from mock counters.
- **Operator-grade ergonomics.** Pause / resume ingest (`p`), clear the visible
  stream (`c`), `/` to enter search mode, `Esc` to leave it. Filters never
  affect the underlying resource counters — display state and accounting state
  are kept strictly separate.

---

## Tech Stack

| Layer            | Choice                                          |
| ---------------- | ----------------------------------------------- |
| Language         | Python 3.10+                                    |
| TUI framework    | [Textual](https://textual.textualize.io/) ≥ 0.80 |
| Rich text engine | [Rich](https://rich.readthedocs.io/) ≥ 13.7     |
| Transport        | Newline-delimited JSON (`.jsonl`)               |
| Concurrency      | Textual worker thread + `asyncio` event loop    |

No database, no broker, no daemon. The contract is a file.

---

## Getting Started

### Prerequisites
- Python 3.10 or newer
- A POSIX or Windows terminal that supports 24-bit colour (Windows Terminal,
  iTerm2, Alacritty, modern `xterm`, etc.)

### Install

```bash
git clone https://github.com/<your-user>/agent-activity-dashboard.git
cd agent-activity-dashboard

python -m venv venv
# Windows
.\venv\Scripts\Activate.ps1
# macOS / Linux
source venv/bin/activate

pip install -r requirements.txt
```

### Run

Open two terminals at the project root.

**Terminal 1 — start a simulated agent feed** (writes one JSON event every
2–5 s to `agent_activity.jsonl`):

```bash
python log_generator.py
```

**Terminal 2 — start the dashboard:**

```bash
python dashboard.py
```

### Keybindings

| Key      | Action                                            |
| -------- | ------------------------------------------------- |
| `/`      | Focus the filter bar (live substring search)      |
| `Esc`    | Leave the filter bar                              |
| `a`      | Show all events                                   |
| `e`      | Toggle: errors-only                               |
| `t`      | Toggle: tool-calls-only                           |
| `p`      | Pause / resume ingest                             |
| `c`      | Clear the visible action stream                   |
| `q`      | Quit                                              |

### Event Schema

Each line in `agent_activity.jsonl` is a single JSON object:

```json
{
  "timestamp":   "2026-05-20T07:51:18.732+00:00",
  "event_type":  "Tool Call",
  "message":     "Edit(src/agent/router.py:142)",
  "token_count": 116
}
```

`event_type` is one of `Thinking`, `Tool Call`, `Observation`, `Error`. Replace
`log_generator.py` with your real agent and the dashboard works unchanged.

---

## Architecture Design

The dashboard is deliberately structured as a single-producer / single-consumer
pipeline with three concurrency boundaries. Each boundary is a contract that
prevents one part of the system from stalling another.

```
+-----------------------------+              +--------------------------------------+
|     Producer process        |              |          Dashboard process           |
|     (agent / log_generator) |              |                                      |
|                             |              |  +-------------------------------+   |
|   loop:                     | append (\n)  |  |  Tail worker  (OS thread)     |   |
|     event = run_step()      |  ──────────► |  |  - reads new bytes from JSONL |   |
|     f.write(json+'\n')      |              |  |  - parses each complete line  |   |
|     f.flush()               |              |  |  - post_message(LogEntry)     |   |
|                             |              |  +---------------┬---------------+   |
+-----------------------------+              |                  │                   |
                                             |          Textual message queue       |
                                             |                  │                   |
                                             |  +---------------▼---------------+   |
                                             |  |    UI thread  (asyncio loop)  |   |
                                             |  |  - on_log_entry handler       |   |
                                             |  |  - updates ResourceState      |   |
                                             |  |  - renders Panels A / B / C   |   |
                                             |  |  - applies active filters     |   |
                                             |  +-------------------------------+   |
                                             +--------------------------------------+
```

**Boundary 1 — Producer ↔ Filesystem.** The agent only knows how to append a
line and flush. No socket, no shared memory, no API contract beyond the JSON
schema. The agent process can crash, restart, or be replaced; the dashboard
keeps tailing the same file.

**Boundary 2 — File ↔ Tail worker.** A Textual `@work(thread=True)` coroutine
runs the blocking I/O — `stat()`, `seek()`, `readline()` — in a dedicated OS
thread. It tracks byte position, handles truncation (`size < position` →
restart), and ignores partial lines (only advances after `\n`). Malformed JSON
is dropped silently, never crashes the worker.

**Boundary 3 — Worker ↔ UI thread.** The worker never touches a widget. For
every parsed event it calls `self.post_message(LogEntry(entry))`. Textual
delivers the message on the event loop, where `on_log_entry` updates state and
repaints. This is what keeps the UI **completely non-blocking**: file I/O,
JSON parsing, and even contention on the file system cannot stall a keypress.

**Display / accounting separation.** Filters mutate which entries Panel A
renders, but `ResourceState.ingest()` is called for every event regardless.
Token totals, cost, and event tallies always reflect ground truth; the filter
is a lens, not a gate.

**Re-render strategy.** The app keeps a `deque(maxlen=2000)` of recent
entries. Changing the filter or the search text wipes Panel A and replays the
deque through the active predicate — so the operator can pivot the view across
historical events without restarting the agent or reloading the file.

---

## Roadmap

- Optional ANSI-only fallback for terminals without 24-bit colour.
- Per-tool latency histogram in Panel B.
- Multi-file tailing (one dashboard, several concurrent agents).
- Export-on-quit: write the current filtered view to a Markdown report.

---

## Author

**Mizumi**
