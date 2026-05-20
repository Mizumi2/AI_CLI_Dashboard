"""Simulate an AI agent by appending JSON lines to agent_activity.jsonl.

Each entry has the shape:

    {
      "timestamp":   "2026-05-20T14:32:11.123+00:00",
      "event_type":  "Thinking" | "Tool Call" | "Observation" | "Error",
      "message":     "<human-readable description>",
      "token_count": <int>
    }

Run:
    venv\\Scripts\\python.exe log_generator.py
"""

from __future__ import annotations

import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

LOG_PATH = Path(__file__).with_name("agent_activity.jsonl")

# Weighted event mix — thinking dominates, errors are rare.
EVENT_TYPES: tuple[str, ...] = ("Thinking", "Tool Call", "Observation", "Error")
EVENT_WEIGHTS: tuple[float, ...] = (0.55, 0.30, 0.10, 0.05)

THINKING_LINES: tuple[str, ...] = (
    "Parsing user intent from the latest message.",
    "Decomposing the task into sub-goals.",
    "Reviewing prior tool outputs for relevant context.",
    "Drafting a candidate plan and scoring alternatives.",
    "Checking constraints against project conventions.",
    "Reconciling conflicting signals from search results.",
    "Selecting the highest-confidence path forward.",
    "Reflecting on whether a simpler approach exists.",
    "Estimating token cost of the next reasoning step.",
    "Verifying assumptions before issuing a tool call.",
)

TOOL_CALLS: tuple[tuple[str, str], ...] = (
    ("Read",       "src/agent/router.py"),
    ("Read",       "configs/agent.toml"),
    ("Grep",       "pattern=handle_event, path=src/"),
    ("Edit",       "src/agent/router.py:142"),
    ("Bash",       "pytest tests/test_router.py -k events"),
    ("WebFetch",   "https://docs.example.com/api/v2"),
    ("Glob",       "**/*.toml"),
    ("Write",      "scripts/migrate_schema.py"),
    ("TaskCreate", "Backfill embeddings for legacy rows"),
)

OBSERVATIONS: tuple[str, ...] = (
    "Tool returned 42 lines in 180 ms.",
    "Tool returned 8 lines in 91 ms.",
    "Tool returned 312 lines in 640 ms.",
    "HTTP 200 in 412 ms, 2 KB payload.",
    "Match count: 17 across 4 files.",
    "Patch applied cleanly to 1 file.",
)

ERRORS: tuple[str, ...] = (
    "Tool 'WebFetch' timed out after 10 s.",
    "FileNotFoundError: configs/missing.toml",
    "JSONDecodeError: unexpected character at line 14.",
    "Permission denied writing to scripts/migrate_schema.py.",
)


def make_entry() -> dict:
    event_type = random.choices(EVENT_TYPES, weights=EVENT_WEIGHTS, k=1)[0]

    if event_type == "Thinking":
        message = random.choice(THINKING_LINES)
        tokens = random.randint(80, 320)
    elif event_type == "Tool Call":
        name, arg = random.choice(TOOL_CALLS)
        message = f"{name}({arg})"
        tokens = random.randint(40, 180)
    elif event_type == "Observation":
        message = random.choice(OBSERVATIONS)
        tokens = random.randint(20, 800)
    else:  # Error
        message = random.choice(ERRORS)
        tokens = random.randint(10, 60)

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "event_type": event_type,
        "message": message,
        "token_count": tokens,
    }


def main() -> None:
    LOG_PATH.touch(exist_ok=True)
    print(f"Appending to {LOG_PATH}")
    print("Press Ctrl+C to stop.\n")

    # buffering=1 → line-buffered; new lines are visible to readers immediately.
    with LOG_PATH.open("a", encoding="utf-8", buffering=1) as f:
        try:
            while True:
                entry = make_entry()
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()
                delay = random.uniform(2.0, 5.0)
                print(
                    f"  {entry['event_type']:<11s}  "
                    f"+{entry['token_count']:>4d} tok   "
                    f"next in {delay:>3.1f}s   "
                    f"{entry['message'][:60]}"
                )
                time.sleep(delay)
        except KeyboardInterrupt:
            print("\nStopped.")
            sys.exit(0)


if __name__ == "__main__":
    main()
