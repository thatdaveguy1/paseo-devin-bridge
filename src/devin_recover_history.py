#!/usr/bin/env python3
"""Recover a session's history from supervisor.log and write a per-session history file.

Usage: python3 recover_history_from_log.py <session_id> [--dry-run] [--start ISO] [--end ISO]
"""
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

LOG_PATH = Path.home() / ".paseo" / "devin-supervisor" / "supervisor.log"
HISTORY_DIR = Path.home() / ".paseo" / "devin-supervisor" / "history"

# Log line timestamp pattern: [2026-06-20T14:47:32Z]
LOG_TS_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\]")

def parse_ts(ts_str: str) -> float:
    """Parse ISO timestamp to epoch seconds."""
    dt = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return dt.timestamp()

def recover(session_id: str, dry_run: bool = False, start_ts: float = 0, end_ts: float = 0) -> int:
    """Extract all PARENT→ session/update notifications for a session from the log.
    Returns count of recovered notifications."""
    recovered = []
    seen_keys = set()  # Deduplicate by content hash

    with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            # Parse timestamp from log line
            ts_match = LOG_TS_RE.match(line)
            if not ts_match:
                continue
            line_ts = parse_ts(ts_match.group(1))

            # Filter by time range if specified
            if start_ts and line_ts < start_ts:
                continue
            if end_ts and line_ts > end_ts:
                continue

            # Only look at PARENT→ lines (notifications sent to paseo)
            if "PARENT→ " not in line:
                continue
            if session_id not in line:
                continue
            # Extract the JSON payload after "PARENT→ "
            idx = line.find("PARENT→ ")
            if idx < 0:
                continue
            payload = line[idx + 8:].strip()
            try:
                msg = json.loads(payload)
            except json.JSONDecodeError:
                continue
            # Only keep session/update notifications
            if msg.get("method") != "session/update":
                continue
            params = msg.get("params", {})
            if params.get("sessionId") != session_id:
                continue
            update = params.get("update", {})
            update_type = update.get("sessionUpdate", "")
            # Skip non-content updates that don't contribute to timeline
            if update_type in ("usage_update", "current_mode_update"):
                continue

            # Content-based dedup: hash the full update payload
            # This handles duplicates from supervisor restarts replaying history
            content_hash = hash(json.dumps(update, sort_keys=True))
            if content_hash in seen_keys:
                continue
            seen_keys.add(content_hash)

            recovered.append(msg)

    print(f"Recovered {len(recovered)} notifications for {session_id}")
    if dry_run:
        # Show type breakdown
        counts = {}
        for r in recovered:
            t = r.get("params", {}).get("update", {}).get("sessionUpdate", "?")
            counts[t] = (counts.get(t, 0) + 1)
        print(f"Types: {json.dumps(counts)}")
        return len(recovered)

    # Write per-session file
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    out_path = HISTORY_DIR / f"{session_id}.json"
    # Cap at 500 like the supervisor does
    data = recovered[-500:]
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print(f"Wrote {len(data)} notifications to {out_path}")
    return len(data)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <session_id> [--dry-run] [--start ISO] [--end ISO]")
        sys.exit(1)
    sid = sys.argv[1]
    dry = "--dry-run" in sys.argv
    start_ts = 0
    end_ts = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--start" and i + 1 < len(sys.argv):
            start_ts = parse_ts(sys.argv[i + 1])
        elif arg == "--end" and i + 1 < len(sys.argv):
            end_ts = parse_ts(sys.argv[i + 1])
    recover(sid, dry_run=dry, start_ts=start_ts, end_ts=end_ts)
