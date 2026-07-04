# paseo-devin-bridge

An [ACP (Agent Communication Protocol)](https://github.com/getpaseo/paseo) supervisor bridge that lets [Paseo](https://github.com/getpaseo/paseo) orchestrate the [Devin CLI](https://devin.ai).

## What it does

Paseo speaks ACP to its providers. The Devin CLI speaks a native ACP dialect that doesn't perfectly match Paseo's expectations. This supervisor sits between them as a stdio ACP provider that:

- **Manages native Devin ACP sessions** — creates, loads, and resumes Devin sessions, mapping Paseo's session IDs to native Devin session names.
- **Pools Devin child processes** — keeps warm children alive for session affinity and faster follow-up turns (configurable pool size).
- **Survives reboots** — persists session mappings to disk and resumes from Devin's `sessions.db` after process restarts, preserving full conversation history.
- **Forwards tool-call client RPCs** — Devin's native ACP sends child-initiated requests (`terminal/create`, `terminal/wait_for_exit`, `fs/read_text_file`, `session/request_permission`, etc.) back through the ACP client. The supervisor forwards these to Paseo and relays the responses.
- **Replays history on reload** — when Paseo reloads an agent, the supervisor replays buffered session history so the UI timeline is preserved.
- **Watches for stuck turns** — a multi-signal watchdog (stderr activity, TCP connections, live terminal commands, pending tool calls) distinguishes "model is thinking" from "model is stuck" and kills genuinely stuck turns.
- **Auto-resumes on retryable errors** — emits a visible "Continue where you left off" message and retries the prompt up to 10 times per turn for stall/internal errors.
- **Forwards images** — supports ACP `ImageContent` blocks in prompts (native ACP only; print-mode fallback drops images).
- **Handles cancellation and replacement** — `session/cancel` is terminal; a new prompt while working cancels the old turn and runs the replacement immediately.

## Architecture

```
┌──────────┐     stdio      ┌────────────┐    spawn     ┌──────────────┐
│  Paseo   │ ──────────────▶│ Supervisor │ ───────────▶ │  devin acp   │
│  daemon  │◀────────────── │            │◀─────────── │  (native)    │
└──────────┘     ACP        └────────────┘   ACP        └──────────────┘
      ▲                            │                            │
      │   client RPCs              │                            │
      │   (terminal, fs,           │◀──── child-initiated ─────┘
      │    permissions)            │      JSON-RPC requests
      └────────────────────────────┘
```

The supervisor is a single Python 3 file with no third-party dependencies — stdlib only.

## Prerequisites

1. **Paseo** — installed and running as a daemon. See [getpaseo/paseo](https://github.com/getpaseo/paseo).
2. **Devin CLI** — installed and authenticated. The supervisor looks for it under `~/.local/share/devin/cli/_versions/` by default (overridable via `DEVIN_SUPERVISOR_VERSIONS_DIR`).

## Installation

### Option A: install script

```bash
git clone https://github.com/thatdaveguy1/paseo-devin-bridge.git
cd paseo-devin-bridge
./install.sh
```

This symlinks `src/devin_paseo_supervisor.py` into `~/.local/bin/devin-paseo-supervisor.py` and creates the `devin-supervisor-stdio` symlink that Paseo's config points at.

### Option B: manual

```bash
git clone https://github.com/thatdaveguy1/paseo-devin-bridge.git
cd paseo-devin-bridge
ln -sf "$(pwd)/src/devin_paseo_supervisor.py" ~/.local/bin/devin-paseo-supervisor.py
ln -sf ~/.local/bin/devin-paseo-supervisor.py ~/.local/bin/devin-supervisor-stdio
```

### Paseo config

Add the `devin` provider to your `~/.paseo/config.json`:

```json
{
  "agents": {
    "providers": {
      "devin": {
        "enabled": true,
        "command": ["~/.local/bin/devin-supervisor-stdio"]
      }
    }
  }
}
```

You may also want a dedicated Devin CLI config file (to isolate Paseo-driven sessions from your normal Devin usage). Point at it via the `DEVIN_SUPERVISOR_CONFIG` env var.

## Configuration

All configuration is via environment variables. The supervisor has no config file of its own — Paseo's provider config sets the env.

### Paths

| Env var | Default | Purpose |
|---|---|---|
| `DEVIN_SUPERVISOR_DIR` | `~/.paseo/devin-supervisor` | State, cache, logs, and per-session history |
| `DEVIN_SUPERVISOR_CONFIG` | `~/.config/devin/paseo-acp-config.json` | Devin CLI config file passed via `--config` |
| `DEVIN_SUPERVISOR_VERSIONS_DIR` | `~/.local/share/devin/cli/_versions` | Where to find the Devin CLI binary |
| `DEVIN_SUPERVISOR_PASEO_AGENTS_DIR` | `~/.paseo/agents` | Paseo agent JSON files (for model reconciliation) |
| `DEVIN_SUPERVISOR_LOCKS_DIR` | `~/.local/share/devin/cli/session_locks` | Devin session lock files |
| `DEVIN_SUPERVISOR_REAL` | _(auto-detected)_ | Override the Devin binary path entirely |

### Timeouts and watchdog

| Env var | Default | Purpose |
|---|---|---|
| `DEVIN_SUPERVISOR_MODE` | `native` | `native` (ACP), `print` (CLI fallback), or `auto` |
| `DEVIN_SUPERVISOR_CACHE_TTL_SECONDS` | `300` | Model/mode cache TTL |
| `DEVIN_SUPERVISOR_SESSION_LOAD_TIMEOUT_SECONDS` | `240` | Native session resume timeout (large sessions can take 60s+) |
| `DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS` | `7200` | Idle timeout — no output for this long kills the turn |
| `DEVIN_SUPERVISOR_HARD_MAX_TURN_SECONDS` | `0` | Absolute wall-clock ceiling; `0` = unbounded |
| `DEVIN_SUPERVISOR_NUDGE_IDLE_SECONDS` | `240` | Nudge threshold for no-output turns |
| `DEVIN_SUPERVISOR_POST_OUTPUT_STALL_GRACE_SECONDS` | `180` | Extra grace after nudge when output was already seen |
| `DEVIN_SUPERVISOR_PENDING_TERMINAL_STALL_SECONDS` | `1800` | Pending terminal command keepalive |
| `DEVIN_SUPERVISOR_STDERR_KEEPALIVE_SECONDS` | `300` | Stderr activity keeps turn alive |
| `DEVIN_SUPERVISOR_NETWORK_KEEPALIVE_SECONDS` | `900` | TCP connections keep turn alive (model waiting for API) |
| `DEVIN_SUPERVISOR_NETWORK_GRACE_SECONDS` | `300` | Grace after TCP closes (processing API response) |
| `DEVIN_SUPERVISOR_CHILD_IDLE_TIMEOUT_SECONDS` | `600` | Idle child recycling |
| `DEVIN_SUPERVISOR_MAX_CHILDREN` | `5` | Max pooled Devin child processes |
| `DEVIN_SUPERVISOR_AUTO_RESUME_MAX_PER_TURN` | `10` | Max auto-resume retries per turn |
| `DEVIN_SUPERVISOR_PROMPT_MAX_RETRIES` | `11` | Max prompt retries (auto-resume + 1) |

### Watchdog keepalive chain

When a turn has been idle past the nudge threshold, the watchdog checks in order before killing:

1. **Live terminal command** — `ps` shows the command is still running
2. **Pending terminal** — terminal command queued but not yet started
3. **Stderr activity** — child produced stderr within `STDERR_KEEPALIVE_SECONDS`
4. **Active TCP** — `lsof` shows established TCP connections (child waiting for API)
5. **Network grace** — TCP closed within last `NETWORK_GRACE_SECONDS` (processing response)
6. **Else** — kill the turn with a stall timeout

This prevents killing long-thinking model turns (GLM-5.2 with 127k+ token context can take 5-10+ minutes of pure thinking time between tool calls).

## Testing

The test suite uses a fake native Devin process to exercise the supervisor's ACP contract, turn state machine, cancellation, watchdog, and child pool — no real Devin CLI needed.

```bash
python3 -m py_compile src/devin_paseo_supervisor.py src/devin_recover_history.py
python3 tests/test_bridge.py
```

## Utility: history recovery

`src/devin_recover_history.py` is a one-shot utility that rebuilds a session's history file from the supervisor log or Devin's `sessions.db`. Useful when a history file is lost or corrupted.

```bash
python3 src/devin_recover_history.py <session-id>
```

## Known limitations

- **Print-mode fallback can't carry images** — `devin -p <text>` only accepts text. Image blocks are logged as `PRINT_PROMPT_IMAGE_DROPPED`.
- **Native Devin `session/cancel` returns `Method not found`** — the supervisor handles this by SIGTERM-ing the child and marking the turn cancelled.
- **Large sessions may need 60s+ load timeout** — sessions with 5000+ message nodes can exceed the default 30s Devin load timeout. The supervisor defaults to 240s.
- **Live Python supervisor processes do not hot-reload** — code changes take effect when Paseo spawns a new supervisor process (new agent or agent reload).
- **macOS and Linux only** — uses `ps`, `lsof`, `fcntl`, and Unix signals.

## License

MIT — see [LICENSE](LICENSE).

## Disclaimer

This project is not affiliated with, endorsed by, or sponsored by Paseo, Cognition, or Devin. It is an independent community bridge between two separate products.
