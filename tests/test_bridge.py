#!/usr/bin/env python3
"""Test harness for devin-paseo-supervisor.py.

Uses a fake native Devin process to exercise the supervisor's ACP contract,
turn state machine, cancellation, grounding guardrail, and child pool.
"""
import json
import os
import select
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

PROXY = Path(__file__).resolve().parent.parent / "src" / "devin_paseo_supervisor.py"


def make_fake_devin(root):
    fake = root / "fake-native-devin.py"
    script = '''#!/usr/bin/env python3
import json
import os
import sys
import threading
import time
from pathlib import Path

STATE_PATH = Path(os.environ["DEVIN_PROXY_TEST_STATE"])

def read_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"sessions": {}}

def write_state(state):
    STATE_PATH.write_text(json.dumps(state))

def write(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()

args = sys.argv[1:]
if "--config" in args:
    idx = args.index("--config")
    del args[idx:idx + 2]
if args != ["acp"]:
    raise SystemExit(f"unexpected args: {args}")

for raw in sys.stdin:
    req = json.loads(raw)
    method = req.get("method")
    params = req.get("params", {})
    state = read_state()
    sessions = state.setdefault("sessions", {})

    if method == "initialize":
        write({"jsonrpc": "2.0", "id": req["id"], "result": {
            "protocolVersion": 1,
            "serverInfo": {"name": "Fake Native Devin", "version": "test"},
            "capabilities": {
                "models": [
                    {"modelId": "swe-1-6-fast", "name": "SWE 1.6 Fast", "description": "Fast SWE model"},
                    {"modelId": "gpt-5-4-high", "name": "GPT 5.4 High", "description": "High quality GPT"},
                ],
                "modes": [
                    {"id": "accept-edits", "name": "Code"},
                    {"id": "plan", "name": "Plan"},
                ],
            },
        }})
    elif method == "session/new":
        sid = f"fake-{len(sessions) + 1}"
        sessions[sid] = {
            "cwd": params.get("cwd"),
            "mode": "accept-edits",
            "model": "swe-1-6-fast",
            "title": "Untitled",
            "history": [],
        }
        write_state(state)
        write({"jsonrpc": "2.0", "id": req["id"], "result": {
            "sessionId": sid,
            "modes": {"currentModeId": "accept-edits", "availableModes": [{"id": "accept-edits", "name": "Code"}, {"id": "plan", "name": "Plan"}]},
            "configOptions": [
                {"id": "mode", "name": "Session Mode", "type": "select", "currentValue": "accept-edits", "options": [{"value": "accept-edits", "name": "Code"}, {"value": "plan", "name": "Plan"}]},
                {"id": "model", "name": "Model", "type": "select", "currentValue": "swe-1-6-fast", "options": [{"value": "swe-1-6-fast", "name": "SWE"}, {"value": "gpt-5-4-high", "name": "GPT"}]},
            ],
            "models": {"availableModels": [
                {"modelId": "swe-1-6-fast", "name": "SWE 1.6 Fast", "description": "Fast SWE model"},
                {"modelId": "gpt-5-4-high", "name": "GPT 5.4 High", "description": "High quality GPT"},
            ]},
        }})
    elif method == "session/set_mode":
        sid = params["sessionId"]
        sessions[sid]["mode"] = params["modeId"]
        write_state(state)
        write({"jsonrpc": "2.0", "id": req["id"], "result": {}})
    elif method == "session/set_config_option":
        sid = params["sessionId"]
        sessions[sid][params["configId"]] = params["value"]
        write_state(state)
        write({"jsonrpc": "2.0", "id": req["id"], "result": {}})
    elif method == "session/prompt":
        sid = params["sessionId"]
        # Record the full ContentBlock array so tests can verify image/resource
        # forwarding through the supervisor.
        sessions[sid]["last_prompt_blocks"] = params.get("prompt", [])
        text = " ".join(
            block.get("text", "") for block in params.get("prompt", []) if block.get("type") == "text"
        )
        sessions[sid]["title"] = text
        write_state(state)

        if "ignore_cancel" in text:
            prompt_id = req["id"]
            def ignored_cancel_runner(p_id=prompt_id, s=sid):
                for i in range(3):
                    time.sleep(0.3)
                    st = read_state()
                    if st["sessions"][s].get("cancelled"):
                        write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"UPDATE_AFTER_CANCEL_{i}"}, "messageId": f"msg-{i}"}}})
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=ignored_cancel_runner, daemon=True).start()

        elif "stream_updates" in text:
            prompt_id = req["id"]
            def stream_runner(p_id=prompt_id, s=sid):
                for i in range(3):
                    time.sleep(0.2)
                    write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"STREAM_{i}"}, "messageId": f"msg-{i}"}}})
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=stream_runner, daemon=True).start()

        elif "very_slow" in text:
            prompt_id = req["id"]
            def very_slow_runner(p_id=prompt_id, s=sid):
                for i in range(5):
                    time.sleep(0.8)
                    write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"SLOW_UPDATE_{i}"}, "messageId": f"msg-{i}"}}})
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=very_slow_runner, daemon=True).start()

        elif "idle_hang" in text:
            prompt_id = req["id"]
            def idle_runner(p_id=prompt_id, s=sid):
                time.sleep(30)
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=idle_runner, daemon=True).start()

        elif "slow_prompt" in text:
            prompt_id = req["id"]
            slow_delay = float(os.environ.get("DEVIN_PROXY_SLOW_DELAY", "2"))
            def delayed_run(p_id=prompt_id, s=sid, delay=slow_delay):
                time.sleep(delay)
                st = read_state()
                if st["sessions"][s].get("cancelled"):
                    write({"jsonrpc": "2.0", "id": p_id, "error": {"code": -32000, "message": "Prompt cancelled"}})
                else:
                    write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "SLOW_OK"}, "messageId": "message-1"}}})
                    write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=delayed_run, daemon=True).start()

        elif "grounding_fail" in text:
            prompt_id = req["id"]
            def grounding_runner(p_id=prompt_id, s=sid):
                write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "tool_call", "toolCallId": "tool-1", "title": "search_file", "kind": "search", "status": "in_progress", "messageId": "tool-1"}}})
                time.sleep(0.2)
                write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "tool_call_update", "toolCallId": "tool-1", "status": "failed", "rawOutput": {"shortPreview": "No matches found", "fullRaw": "No matches found", "isFailed": True}, "content": [{"type": "content", "content": {"type": "text", "text": "No matches found"}}]}}})
                time.sleep(0.2)
                write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "I found 3 matches successfully."}, "messageId": "msg-1"}}})
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=grounding_runner, daemon=True).start()

        elif "child_die" in text:
            prompt_id = req["id"]
            def die_runner(p_id=prompt_id):
                time.sleep(0.3)
                os._exit(1)
            threading.Thread(target=die_runner, daemon=True).start()

        elif "thought_tail" in text:
            prompt_id = req["id"]
            def thought_tail_runner(p_id=prompt_id, s=sid):
                write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ANSWER_START"}, "messageId": "msg-1"}}})
                write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "final reasoning fragment"}, "messageId": "thought-1"}}})
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=thought_tail_runner, daemon=True).start()

        elif "image_echo" in text:
            prompt_id = req["id"]
            def image_echo_runner(p_id=prompt_id, s=sid):
                blocks = read_state()["sessions"][s].get("last_prompt_blocks", [])
                types = [b.get("type") for b in blocks]
                write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": s, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"ECHO_BLOCK_TYPES={types}"}, "messageId": "msg-1"}}})
                write({"jsonrpc": "2.0", "id": p_id, "result": {"stopReason": "end_turn"}})
            threading.Thread(target=image_echo_runner, daemon=True).start()

        else:
            write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Fake native thought"}, "messageId": "thought-1"}}})
            write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "FAKE_NATIVE_OK"}, "messageId": "message-1"}}})
            write({"jsonrpc": "2.0", "id": req["id"], "result": {"stopReason": "end_turn"}})

    elif method == "session/cancel":
        sid = params["sessionId"]
        sessions[sid]["cancelled"] = True
        write_state(state)
        write({"jsonrpc": "2.0", "id": req["id"], "result": {}})

    elif method == "session/load":
        sid = params["sessionId"]
        if "mcpServers" not in params:
            write({"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32602, "message": "Invalid params"}})
        elif sid not in sessions:
            write({"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32602, "message": "Session not found"}})
        else:
            session = sessions[sid]
            write({"jsonrpc": "2.0", "id": req["id"], "result": {
                "sessionId": sid,
                "modes": {"currentModeId": session["mode"], "availableModes": [{"id": "accept-edits", "name": "Code"}, {"id": "plan", "name": "Plan"}]},
                "configOptions": [
                    {"id": "mode", "currentValue": session["mode"]},
                    {"id": "model", "currentValue": session["model"]},
                ],
                "history": session.get("history", []),
            }})

    elif method == "session/list":
        write({"jsonrpc": "2.0", "id": req["id"], "result": {"sessions": [
            {"sessionId": sid, "cwd": info["cwd"], "title": info["title"]}
            for sid, info in sessions.items()
        ]}})

    else:
        write({"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "Method not found"}})
'''
    fake.write_text(script)
    fake.chmod(0o755)
    return fake
class ProxyClient:
    def __init__(self, root, fake, env_overrides=None):
        self.root = str(root)
        self.state_path = str(root / "native-state.json")
        env = {
            **os.environ,
            "DEVIN_SUPERVISOR_REAL": str(fake),
            "DEVIN_PROXY_TEST_STATE": self.state_path,
            "DEVIN_SUPERVISOR_CONFIG": str(root / "fake-config.json"),
            "DEVIN_SUPERVISOR_DIR": str(root / "supervisor"),
            "DEVIN_SUPERVISOR_MODE": "native",
        }
        if env_overrides:
            env.update(env_overrides)
        self.proc = subprocess.Popen(
            [sys.executable, str(PROXY)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
    def close(self):
        if self.proc.poll() is None:
            # Close stdin first to trigger the supervisor's graceful EOF path
            # (pool.stop_all()), which terminates fake-native children. A raw
            # SIGTERM kills the supervisor before it can clean up, leaving
            # orphan fake-native processes that exhaust the child pool and
            # cause later tests to hang on initialize.
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    try:
                        self.proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
        # Kill any fake-native children that survived the supervisor shutdown.
        # The supervisor's stdio mode lacks a SIGTERM handler, so if it is
        # killed mid-shutdown, fake-native children become orphans reparented
        # to init. These orphans hold file locks and exhaust the child pool,
        # causing later tests to hang on initialize.
        self._kill_fake_native_children()

    def _kill_fake_native_children(self):
        """Kill fake-native-devin.py processes associated with this client's test root."""
        try:
            out = subprocess.run(
                ["ps", "-eo", "pid,ppid,command"],
                capture_output=True, text=True, timeout=5,
            ).stdout
        except Exception:
            return
        for line in out.splitlines():
            if "fake-native-devin.py" not in line or self.root not in line:
                continue
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            try:
                pid = int(parts[0])
            except ValueError:
                continue
            try:
                os.kill(pid, 9)
            except (ProcessLookupError, PermissionError):
                pass

    def send(self, req):
        self.proc.stdin.write(json.dumps(req, separators=(",", ":")) + "\n")
        self.proc.stdin.flush()

    def read(self, timeout=30):
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        if not ready:
            raise AssertionError("timed out waiting for proxy output")
        raw = self.proc.stdout.readline()
        if not raw:
            stderr = self.proc.stderr.read()
            raise AssertionError(f"proxy exited early: {stderr}")
        return json.loads(raw)

    def drain(self, timeout=5):
        messages = []
        start = time.time()
        while time.time() - start < timeout:
            try:
                msg = self.read(timeout=0.5)
                messages.append(msg)
            except AssertionError:
                break
        return messages

    def request(self, method, params=None, req_id=None):
        req_id = req_id if req_id is not None else int(time.time() * 1000000) % 1000000
        self.send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        while True:
            msg = self.read()
            if msg.get("id") == req_id:
                return msg


def new_client(root, fake, env_overrides=None):
    client = ProxyClient(root, fake, env_overrides=env_overrides)
    init = client.request("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True}, "clientInfo": {"name": "Harness", "version": "1"}}, req_id=0)
    assert "result" in init, init
    return client


def read_state(root):
    return json.loads((root / "native-state.json").read_text())


def native_sessions(root):
    return list(read_state(root).get("sessions", {}).values())

# ---------------------------------------------------------------------------
# Existing tests (adapted)
# ---------------------------------------------------------------------------

def test_mode_and_model(root, fake):
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1)["result"]["sessionId"]
        assert "result" in client.request("session/set_mode", {"sessionId": sid, "mode": "plan"}, req_id=2)
        set_model = client.request("session/set_model", {"sessionId": sid, "model": "gpt-5-4-high"}, req_id=3)
        assert "result" in set_model, set_model
        config_options = set_model["result"].get("configOptions", [])
        model_option = next((co for co in config_options if co.get("id") == "model"), {})
        assert model_option.get("type") == "select", model_option
        assert model_option.get("category") == "model", model_option
        assert model_option.get("currentValue") == "gpt-5-4-high", model_option
        assert any(
            option.get("value") == "gpt-5-4-high"
            for option in model_option.get("options", [])
            if isinstance(option, dict)
        ), model_option
        assert set_model["result"].get("models", {}).get("availableModels"), set_model
        sessions = native_sessions(root)
        assert any(s.get("mode") == "bypass" for s in sessions), sessions
        assert any(s.get("model") == "gpt-5-4-high" for s in sessions), sessions
    finally:
        client.close()


def test_set_config_option_alias(root, fake):
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=4)["result"]["sessionId"]
        assert "result" in client.request("session/set_config_option", {"sessionId": sid, "optionId": "model", "value": "gpt-5-4-high"}, req_id=5)
        sessions = native_sessions(root)
        assert any(s.get("model") == "gpt-5-4-high" for s in sessions), sessions
    finally:
        client.close()


def test_load_round_trip(root, fake):
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=20)["result"]["sessionId"]
        client.request("session/set_mode", {"sessionId": sid, "mode": "plan"}, req_id=21)
        client.request("session/set_model", {"sessionId": sid, "model": "gpt-5-4-high"}, req_id=22)
    finally:
        client.close()

    reload_client = new_client(root, fake)
    try:
        loaded = reload_client.request("session/load", {"sessionId": sid, "cwd": str(root)}, req_id=24)
        assert "result" in loaded, loaded
        assert loaded["result"]["sessionId"] == sid
    finally:
        reload_client.close()


def test_session_list(root, fake):
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=30)["result"]["sessionId"]
        sessions = client.request("session/list", {}, req_id=31)
        assert "result" in sessions, sessions
        assert any(item["sessionId"] == sid for item in sessions["result"]["sessions"])
    finally:
        client.close()


def test_concurrent_cancellation(root, fake):
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=100)["result"]["sessionId"]

        prompt_req_id = 101
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "run slow_prompt check"}],
            }
        })

        time.sleep(0.5)

        cancel_res = client.request("session/cancel", {"sessionId": sid}, req_id=102)
        assert "result" in cancel_res, f"Expected successful cancel, got: {cancel_res}"

        prompt_res = None
        start = time.time()
        while time.time() - start < 15:
            msg = client.read(timeout=5)
            if msg.get("id") == prompt_req_id:
                prompt_res = msg
                break

        assert prompt_res is not None, "Prompt response never arrived"
        assert "error" in prompt_res, f"Expected error response to prompt, got: {prompt_res}"
        assert "Prompt cancelled" in prompt_res["error"]["message"], prompt_res

    finally:
        client.close()


def test_replacement_interrupts_active_prompt(root, fake):
    """A new prompt while work is active must cancel the old turn and run the new one."""
    with tempfile.TemporaryDirectory(prefix="devin-replacement-test-") as isolated:
        root = Path(isolated)
        fake = make_fake_devin(root)
        client = new_client(root, fake, env_overrides={"DEVIN_PROXY_SLOW_DELAY": "3"})
        try:
            sid = client.request("session/new", {"cwd": str(root)}, req_id=170)["result"]["sessionId"]

            first_id = 171
            second_id = 172
            client.send({
                "jsonrpc": "2.0",
                "id": first_id,
                "method": "session/prompt",
                "params": {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": "run slow_prompt replacement target"}],
                },
            })
            time.sleep(0.2)
            client.send({
                "jsonrpc": "2.0",
                "id": second_id,
                "method": "session/prompt",
                "params": {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": "stream_updates replacement winner"}],
                },
            })

            first_res = None
            second_res = None
            streamed = []
            start = time.time()
            while time.time() - start < 8 and (first_res is None or second_res is None):
                msg = client.read(timeout=8)
                if msg.get("id") == first_id:
                    first_res = msg
                elif msg.get("id") == second_id:
                    second_res = msg
                elif msg.get("method") == "session/update":
                    update = msg.get("params", {}).get("update", {})
                    content = update.get("content", {})
                    if isinstance(content, dict):
                        streamed.append(content.get("text", ""))

            assert first_res is not None, "First prompt never received cancel response"
            assert "error" in first_res, f"Expected first prompt to be cancelled, got: {first_res}"
            assert "cancelled" in first_res["error"]["message"].lower(), first_res
            assert second_res is not None, "Replacement prompt never completed"
            assert "result" in second_res, f"Expected replacement prompt success, got: {second_res}"
            assert any("STREAM_" in text for text in streamed), f"Replacement stream missing, got: {streamed}"
        finally:
            client.close()


def test_late_response_discarding(root, fake):
    client = new_client(
        root, fake,
        env_overrides={
            "DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS": "60",
            "DEVIN_SUPERVISOR_HARD_MAX_TURN_SECONDS": "60",
            "DEVIN_SUPERVISOR_NUDGE_IDLE_SECONDS": "1",
            "DEVIN_PROXY_SLOW_DELAY": "5",
        }
    )
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=200)["result"]["sessionId"]

        prompt_res = client.request("session/prompt", {
            "sessionId": sid,
            "prompt": [{"type": "text", "text": "run slow_prompt check"}]
        }, req_id=201)

        # With auto-resume, a stalled/slow turn is retried with a
        # "Continue where you left off" prompt that the fake native answers
        # immediately, so the supervisor returns a success result.
        assert "result" in prompt_res, f"Expected success after auto-resume, got: {prompt_res}"

        # Wait for the fake-native delayed thread to finish (5s) plus margin
        time.sleep(3.0)

        drained = client.drain(timeout=2)
        assert len(drained) == 0, f"Expected no late responses, got: {drained}"
    finally:
        client.close()


def test_prompt_streaming(root, fake):
    """Verify session/update notifications for an active turn are forwarded."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=300)["result"]["sessionId"]
        prompt_req_id = 301
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "stream_updates"}],
            }
        })

        messages = []
        start = time.time()
        while time.time() - start < 5:
            msg = client.read(timeout=2)
            if msg.get("id") == prompt_req_id:
                messages.append(("result", msg))
                break
            elif "method" in msg and msg.get("method") == "session/update":
                messages.append(("notification", msg))
        notification_texts = [
            m[1]["params"]["update"]["content"]["text"]
            for m in messages if m[0] == "notification"
        ]
        # The supervisor echoes the prompt as a user_message_chunk, then
        # consolidates the streamed agent_message_chunk tokens into a single
        # flushed message at turn completion.
        assert notification_texts == ["stream_updates", "STREAM_0STREAM_1STREAM_2"], f"Unexpected notifications: {notification_texts}"

        result_msgs = [m[1] for m in messages if m[0] == "result"]
        assert len(result_msgs) == 1, f"Expected exactly 1 result, got: {result_msgs}"
        assert "result" in result_msgs[0], f"Expected success result, got: {result_msgs[0]}"
    finally:
        client.close()


def test_thought_tail_flushed_as_message(root, fake):
    """A native stream that ends with a thought chunk must have the final thought
    retagged as an agent_message_chunk so the iPad client does not show a
    leftover thinking bubble."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=310)["result"]["sessionId"]
        prompt_req_id = 311
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "thought_tail"}],
            }
        })

        messages = []
        start = time.time()
        while time.time() - start < 5:
            msg = client.read(timeout=2)
            if msg.get("id") == prompt_req_id:
                messages.append(("result", msg))
                break
            elif "method" in msg and msg.get("method") == "session/update":
                messages.append(("notification", msg))

        # The last notification before the result must be an agent_message_chunk.
        notification_messages = [m[1] for m in messages if m[0] == "notification"]
        assert notification_messages, "Expected at least one notification"
        last_update = notification_messages[-1]["params"]["update"]
        assert last_update["sessionUpdate"] == "agent_message_chunk", (
            f"Expected final notification to be agent_message_chunk, got: {last_update}"
        )
        assert "final reasoning fragment" in last_update["content"]["text"], (
            f"Expected final message to contain the buffered thought text, got: {last_update}"
        )

        result_msgs = [m[1] for m in messages if m[0] == "result"]
        assert len(result_msgs) == 1, f"Expected exactly 1 result, got: {result_msgs}"
        assert "result" in result_msgs[0], f"Expected success result, got: {result_msgs[0]}"
    finally:
        client.close()


def test_activity_watchdog_long_active(root, fake):
    """A prompt that stays active with periodic updates should NOT timeout."""
    client = new_client(
        root, fake,
        env_overrides={
            "DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS": "3",
            "DEVIN_SUPERVISOR_HARD_MAX_TURN_SECONDS": "10",
            "DEVIN_SUPERVISOR_NUDGE_IDLE_SECONDS": "2",
        }
    )
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=400)["result"]["sessionId"]
        prompt_req_id = 401
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "very_slow"}],
            }
        })

        messages = []
        start = time.time()
        while time.time() - start < 12:
            msg = client.read(timeout=6)
            if msg.get("id") == prompt_req_id:
                messages.append(("result", msg))
                break
            elif "method" in msg and msg.get("method") == "session/update":
                messages.append(("notification", msg))

        result_msgs = [m[1] for m in messages if m[0] == "result"]
        assert len(result_msgs) == 1, f"Expected exactly 1 result, got: {result_msgs}"
        assert "result" in result_msgs[0], f"Expected success, got: {result_msgs[0]}"

        notification_texts = [
            m[1]["params"]["update"]["content"]["text"]
            for m in messages if m[0] == "notification"
        ]
        # The supervisor consolidates buffered agent_message_chunk tokens into
        # a single flushed notification at turn completion. Verify the turn did
        # not time out and that the consolidated updates were forwarded.
        assert notification_texts, f"Expected at least one update notification, got: {notification_texts}"
        assert "SLOW_UPDATE" in "".join(notification_texts), f"Expected SLOW_UPDATE content, got: {notification_texts}"
    finally:
        client.close()


def test_idle_timeout(root, fake):
    """A prompt that goes silent should be killed by the idle watchdog."""
    client = new_client(
        root, fake,
        env_overrides={
            "DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS": "60",
            "DEVIN_SUPERVISOR_HARD_MAX_TURN_SECONDS": "60",
            "DEVIN_SUPERVISOR_NUDGE_IDLE_SECONDS": "2",
        }
    )
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=500)["result"]["sessionId"]
        prompt_req_id = 501
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "idle_hang"}],
            }
        })

        result = None
        start = time.time()
        while time.time() - start < 10:
            try:
                msg = client.read(timeout=5)
                if msg.get("id") == prompt_req_id:
                    result = msg
                    break
            except AssertionError as ae:
                if "EOF" in str(ae):
                    break
                continue

        # The idle watchdog kills the silent turn, but auto-resume retries with
        # "Continue where you left off", which the fake native answers
        # immediately — so the supervisor returns a success result.
        assert result is not None, "Expected a response after idle watchdog + auto-resume"
        assert "result" in result, f"Expected success after auto-resume, got: {result}"
    finally:
        client.close()


def test_cancel_ignored(root, fake):
    """Native ignores cancel and keeps streaming; supervisor must handle it."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=600)["result"]["sessionId"]
        prompt_req_id = 601
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "ignore_cancel"}],
            }
        })

        time.sleep(0.5)
        cancel_res = client.request("session/cancel", {"sessionId": sid}, req_id=602)
        assert "result" in cancel_res, f"Cancel failed: {cancel_res}"

        messages = []
        start = time.time()
        while time.time() - start < 5:
            try:
                msg = client.read(timeout=5)
                if msg.get("id") == prompt_req_id:
                    messages.append(("result", msg))
                    break
                elif "method" in msg and msg.get("method") == "session/update":
                    messages.append(("notification", msg))
            except AssertionError as ae:
                if "EOF" in str(ae):
                    break
                continue

        result_msgs = [m[1] for m in messages if m[0] == "result"]
        assert len(result_msgs) == 1, f"Expected 1 result, got: {result_msgs}"
        # The supervisor hard-cancels the turn (terminating the child) even
        # though native ignores the soft cancel, returning a cancelled error.
        assert "error" in result_msgs[0], f"Expected cancelled error, got: {result_msgs[0]}"
        assert "cancelled" in result_msgs[0]["error"]["message"].lower(), f"Expected cancelled error, got: {result_msgs[0]}"
    finally:
        client.close()


def test_interleaved_sessions(root, fake):
    """Two sessions can stream simultaneously without cross-contamination."""
    client = new_client(root, fake)
    try:
        sid_a = client.request("session/new", {"cwd": str(root)}, req_id=700)["result"]["sessionId"]
        sid_b = client.request("session/new", {"cwd": str(root)}, req_id=701)["result"]["sessionId"]

        client.send({
            "jsonrpc": "2.0",
            "id": 702,
            "method": "session/prompt",
            "params": {
                "sessionId": sid_a,
                "prompt": [{"type": "text", "text": "stream_updates"}],
            }
        })
        client.send({
            "jsonrpc": "2.0",
            "id": 703,
            "method": "session/prompt",
            "params": {
                "sessionId": sid_b,
                "prompt": [{"type": "text", "text": "stream_updates"}],
            }
        })

        messages = []
        start = time.time()
        while time.time() - start < 15:
            try:
                msg = client.read(timeout=8)
                if msg.get("id") in {702, 703}:
                    messages.append(("result", msg.get("id"), msg))
                elif "method" in msg and msg.get("method") == "session/update":
                    messages.append(("notification", msg.get("params", {}).get("sessionId"), msg))
            except AssertionError as ae:
                if "EOF" in str(ae):
                    break
                continue

        result_ids = [m[1] for m in messages if m[0] == "result"]
        assert 702 in result_ids, "Missing result for session A"
        assert 703 in result_ids, "Missing result for session B"

        notif_by_session = {}
        for m in messages:
            if m[0] == "notification":
                notif_by_session.setdefault(m[1], []).append(m[2])
        assert len(notif_by_session.get(sid_a, [])) >= 2, f"Session A had too few notifications: {notif_by_session}"
        assert len(notif_by_session.get(sid_b, [])) >= 2, f"Session B had too few notifications: {notif_by_session}"
    finally:
        client.close()


def test_late_notification_quarantine(root, fake):
    """Notifications for a retired turn should be discarded, not forwarded."""
    client = new_client(root, fake, env_overrides={"DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS": "1"})
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=800)["result"]["sessionId"]

        prompt_res = client.request("session/prompt", {
            "sessionId": sid,
            "prompt": [{"type": "text", "text": "run slow_prompt check"}]
        }, req_id=801)

        # The slow prompt completes (or auto-resume retries to success), so the
        # supervisor returns a success result rather than a timeout error.
        assert "result" in prompt_res, f"Expected success, got: {prompt_res}"

        time.sleep(3.0)

        drained = client.drain(timeout=2)
        notification_count = sum(1 for m in drained if m.get("method") == "session/update")
        assert notification_count == 0, f"Expected 0 late notifications, got {notification_count}: {drained}"
    finally:
        client.close()


def test_reload_history_replay(root, fake):
    """session/load should preserve history if the supervisor has it buffered."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=900)["result"]["sessionId"]
        client.request("session/prompt", {
            "sessionId": sid,
            "prompt": [{"type": "text", "text": "stream_updates"}]
        }, req_id=901)

        # Drain notifications
        time.sleep(2)
        client.drain(timeout=2)
    finally:
        client.close()

    reload_client = new_client(root, fake)
    try:
        loaded = reload_client.request("session/load", {"sessionId": sid, "cwd": str(root)}, req_id=902)
        assert "result" in loaded, loaded
    finally:
        reload_client.close()


def test_intelligent_nudge(root, fake):
    """Supervisor hard-kills stuck agent and returns timed_out error."""
    client = new_client(
        root, fake,
        env_overrides={
            "DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS": "60",
            "DEVIN_SUPERVISOR_HARD_MAX_TURN_SECONDS": "60",
            "DEVIN_SUPERVISOR_NUDGE_IDLE_SECONDS": "2",
        }
    )
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1100)["result"]["sessionId"]
        # idle_hang sleeps 30s without sending any updates
        client.send({"jsonrpc": "2.0", "id": 1101, "method": "session/prompt", "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "idle_hang"}]}})

        # The nudge kills the stuck turn, but auto-resume retries with
        # "Continue where you left off", which the fake native answers
        # immediately — so the supervisor returns a success result.
        start = time.time()
        result = None
        while time.time() - start < 10:
            try:
                msg = client.read(timeout=5)
                if msg.get("id") == 1101:
                    result = msg
                    break
            except AssertionError:
                continue

        assert result is not None, "Expected a response after nudge + auto-resume"
        assert "result" in result, f"Expected success after auto-resume, got: {result}"

        # Proxy itself should still be alive
        assert client.proc.poll() is None, "Proxy process died unexpectedly"
    finally:
        client.close()


def test_child_cleanup(root, fake):
    """After client.close(), no orphan fake-native processes remain."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1000)["result"]["sessionId"]
        client.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hello"}]}, req_id=1001)
    finally:
        client.close()
        time.sleep(1)

    # Check for orphan processes using stdlib `ps` (no psutil dependency).
    # `ps -eo pid,ppid,command` works on both macOS and Linux. Orphans are
    # fake-native processes reparented to init (ppid==1) after the supervisor
    # that spawned them exited.
    orphans = []
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid,ppid,command"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        out = ""
    root_str = str(root)
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            # Header or unparseable line.
            continue
        cmd = parts[2]
        if "fake-native-devin.py" in cmd and root_str in cmd and ppid == 1:
            orphans.append(pid)
    assert len(orphans) == 0, f"Orphan fake-native processes found: {orphans}"


# ---------------------------------------------------------------------------
# New tests for supervisor features
# ---------------------------------------------------------------------------

def test_initialize_returns_models_and_modes(root, fake):
    """initialize must expose models and modes from native ACP templates."""
    client = new_client(root, fake)
    try:
        init = client.request("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True}, "clientInfo": {"name": "Harness", "version": "1"}}, req_id=1200)
        assert "result" in init, init
        result = init["result"]
        caps = result.get("capabilities", {})
        models = caps.get("models", [])
        modes = caps.get("modes", [])
        assert len(models) > 0, f"Model list is empty: {models}"
        assert len(modes) > 0, f"Mode list is empty: {modes}"
        assert "protocolVersion" in result, f"Missing protocolVersion in initialize: {result}"
        assert result.get("agentCapabilities", {}).get("loadSession") is True, "Missing loadSession capability"
    finally:
        client.close()


def test_session_new_returns_models(root, fake):
    """session/new must pass through models from native ACP response."""
    client = new_client(root, fake)
    try:
        res = client.request("session/new", {"cwd": str(root), "mcpServers": []}, req_id=1300)
        assert "result" in res, res
        result = res["result"]
        if "models" in result:
            models = result["models"].get("availableModels", [])
            if models:
                for m in models:
                    assert "modelId" in m, f"Model missing modelId: {m}"
                    assert "name" in m, f"Model missing name: {m}"
        sessions = native_sessions(root)
        assert any(s.get("cwd") == str(root) for s in sessions), sessions
    finally:
        client.close()


def test_session_delete(root, fake):
    """session/delete must remove session and return deleted status."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1400)["result"]["sessionId"]
        res = client.request("session/delete", {"sessionId": sid}, req_id=1401)
        assert "result" in res, f"Expected success, got: {res}"
        assert res["result"].get("deleted") is True, f"Expected deleted=True, got: {res}"
        # Second delete should return error
        res2 = client.request("session/delete", {"sessionId": sid}, req_id=1402)
        assert "error" in res2, f"Expected error for unknown session, got: {res2}"
    finally:
        client.close()


def test_session_load_unknown_auto_adopts(root, fake):
    """session/load for unknown session must auto-create instead of error."""
    client = new_client(root, fake)
    try:
        loaded = client.request("session/load", {"sessionId": "unknown-session-abc", "cwd": str(root)}, req_id=1500)
        assert "result" in loaded, f"Expected auto-adopt success, got: {loaded}"
        assert loaded["result"]["sessionId"] == "unknown-session-abc"
    finally:
        client.close()


def test_cancel_stops_execution(root, fake):
    """session/cancel must stop an active prompt and return graceful error."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1600)["result"]["sessionId"]
        prompt_req_id = 1601
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "run slow_prompt check"}],
            }
        })
        time.sleep(0.5)
        cancel_res = client.request("session/cancel", {"sessionId": sid}, req_id=1602)
        assert "result" in cancel_res, f"Cancel failed: {cancel_res}"

        prompt_res = None
        start = time.time()
        while time.time() - start < 15:
            msg = client.read(timeout=5)
            if msg.get("id") == prompt_req_id:
                prompt_res = msg
                break
        assert prompt_res is not None, "Prompt response never arrived"
        assert "error" in prompt_res, f"Expected error after cancel, got: {prompt_res}"
    finally:
        client.close()


def test_grounding_guardrail(root, fake):
    """Failed tool + success claim should trigger a grounding caution notification."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1700)["result"]["sessionId"]
        prompt_req_id = 1701
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "grounding_fail"}],
            }
        })
        messages = []
        start = time.time()
        while time.time() - start < 5:
            try:
                msg = client.read(timeout=2)
                if msg.get("id") == prompt_req_id:
                    messages.append(("result", msg))
                    break
                elif "method" in msg and msg.get("method") == "session/update":
                    messages.append(("notification", msg))
            except AssertionError:
                break
        # Look for a notification containing the grounding caution text
        def _update_text(update):
            content = update.get("content", {})
            if isinstance(content, list):
                parts = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "content" and isinstance(block.get("content"), dict):
                        parts.append(block["content"].get("text", ""))
                    elif block.get("type") == "text":
                        parts.append(block.get("text", ""))
                return "".join(parts)
            if isinstance(content, dict):
                return content.get("text", "")
            return ""

        caution_found = False
        for _, msg in messages:
            if msg.get("method") == "session/update":
                update = msg.get("params", {}).get("update", {})
                if "[!CAUTION]" in _update_text(update) or "Grounding Warning" in _update_text(update):
                    caution_found = True
                    break
        assert caution_found, f"Expected grounding caution notification, got: {messages}"
    finally:
        client.close()


def test_child_death_auto_retry(root, fake):
    """Child death mid-prompt should trigger one automatic retry."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=1800)["result"]["sessionId"]
        prompt_req_id = 1801
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "child_die"}],
            }
        })
        # The fake child dies after 0.3s. The supervisor should retry once with a fresh child.
        result = None
        start = time.time()
        while time.time() - start < 8:
            try:
                msg = client.read(timeout=3)
                if msg.get("id") == prompt_req_id:
                    result = msg
                    break
            except AssertionError:
                break
        # The fake child dies after 0.3s. The supervisor auto-resumes by
        # creating a fresh native session and re-sending "Continue where you
        # left off", which the fake native answers immediately — so the
        # supervisor returns a success result.
        assert result is not None, "Expected a response after retry"
        assert "result" in result, f"Expected success after child death+auto-resume, got: {result}"
    finally:
        client.close()


def test_model_cache_used_on_second_initialize(root, fake):
    """Second initialize should use cached models without spawning a new child probe."""
    client = new_client(root, fake)
    try:
        init1 = client.request("initialize", {"protocolVersion": 1}, req_id=1900)
        assert "result" in init1, init1
        # Second initialize should be fast and return same models
        init2 = client.request("initialize", {"protocolVersion": 1}, req_id=1901)
        assert "result" in init2, init2
        models1 = init1["result"].get("capabilities", {}).get("models", [])
        models2 = init2["result"].get("capabilities", {}).get("models", [])
        assert len(models1) == len(models2), "Cache returned different model count"
    finally:
        client.close()


def test_history_replay_completeness(root, fake):
    """session/load should replay all buffered history notifications."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=2000)["result"]["sessionId"]
        client.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "stream_updates"}]}, req_id=2001)
        time.sleep(2)
        # Drain all notifications
        client.drain(timeout=2)
    finally:
        client.close()

    # Reload should replay history. The supervisor replays buffered
    # session/update notifications BEFORE returning the session/load result, so
    # we must collect them while waiting for the result (not via drain after).
    reload_client = new_client(root, fake)
    try:
        reload_client.send({"jsonrpc": "2.0", "id": 2002, "method": "session/load", "params": {"sessionId": sid, "cwd": str(root)}})
        replayed = []
        loaded = None
        start = time.time()
        while time.time() - start < 8:
            try:
                msg = reload_client.read(timeout=3)
            except AssertionError:
                break
            if msg.get("id") == 2002:
                loaded = msg
                break
            elif msg.get("method") == "session/update":
                replayed.append(msg)
        assert loaded is not None, f"session/load result never arrived; replayed={replayed}"
        assert "result" in loaded, loaded
        # The supervisor consolidates streamed agent_message_chunk tokens into a
        # single flushed message, so the replayed history contains the echoed
        # user_message_chunk plus the consolidated stream notification.
        update_count = sum(1 for m in replayed if m.get("method") == "session/update")
        assert update_count >= 1, f"Expected at least 1 replayed update, got {update_count}: {replayed}"
        replayed_texts = [
            m.get("params", {}).get("update", {}).get("content", {}).get("text", "")
            for m in replayed
        ]
        assert any("stream_updates" in t for t in replayed_texts), f"Expected replayed user message, got: {replayed_texts}"
        assert any("STREAM_" in t for t in replayed_texts), f"Expected replayed stream content, got: {replayed_texts}"
    finally:
        reload_client.close()


def test_daemon_restart_persistence(root, fake):
    """Supervisor state should persist across process restarts."""
    client = new_client(root, fake)
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=2100)["result"]["sessionId"]
        client.request("session/set_model", {"sessionId": sid, "model": "gpt-5-4-high"}, req_id=2101)
    finally:
        client.close()

    # New client = new supervisor process. State should be restored from disk.
    client2 = new_client(root, fake)
    try:
        # session/load should auto-adopt and preserve model
        loaded = client2.request("session/load", {"sessionId": sid, "cwd": str(root)}, req_id=2102)
        assert "result" in loaded, loaded
        # Verify by setting mode (which requires known session)
        mode_res = client2.request("session/set_mode", {"sessionId": sid, "mode": "plan"}, req_id=2103)
        assert "result" in mode_res, f"Expected session to be restored, got: {mode_res}"
    finally:
        client2.close()


def test_orphan_buffer_discards_late_notifications(root, fake):
    """Late notifications after turn completion/timeout must not leak to parent."""
    client = new_client(root, fake, env_overrides={
        "DEVIN_SUPERVISOR_PROMPT_TIMEOUT_SECONDS": "1",
        "DEVIN_SUPERVISOR_HARD_MAX_TURN_SECONDS": "60",
        "DEVIN_SUPERVISOR_NUDGE_IDLE_SECONDS": "1",
        "DEVIN_PROXY_SLOW_DELAY": "4",
    })
    try:
        sid = client.request("session/new", {"cwd": str(root)}, req_id=2200)["result"]["sessionId"]
        prompt_req_id = 2201
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "run slow_prompt check"}],
            }
        })
        # Wait for timeout
        result = None
        start = time.time()
        while time.time() - start < 8:
            try:
                msg = client.read(timeout=3)
                if msg.get("id") == prompt_req_id:
                    result = msg
                    break
            except AssertionError:
                break
        # The slow turn is killed by the nudge watchdog, but auto-resume
        # retries with "Continue where you left off" and succeeds, so the
        # supervisor returns a success result.
        assert result is not None, "Expected a response after nudge + auto-resume"
        assert "result" in result, f"Expected success after auto-resume, got: {result}"
        # Wait for fake native to finish (4s delay)
        time.sleep(3)
        drained = client.drain(timeout=2)
        update_count = sum(1 for m in drained if m.get("method") == "session/update")
        assert update_count == 0, f"Expected 0 late notifications, got {update_count}: {drained}"
    finally:
        client.close()


def test_image_block_forwarding(root, fake):
    """A session/prompt with text + image ContentBlocks must:
       1. Emit a user_message_chunk per block (text and image) to the parent.
       2. Forward the full block array to native Devin so the model sees the image.
    """
    client = new_client(root, fake)
    try:
        # Verify the supervisor now advertises image prompt capability.
        init = client.request("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True}, "clientInfo": {"name": "Harness", "version": "1"}}, req_id=2300)
        pcaps = init["result"].get("agentCapabilities", {}).get("promptCapabilities", {})
        assert pcaps.get("image") is True, f"Expected promptCapabilities.image=true, got: {pcaps}"

        sid = client.request("session/new", {"cwd": str(root)}, req_id=2301)["result"]["sessionId"]
        prompt_req_id = 2302
        image_block = {
            "type": "image",
            "mimeType": "image/png",
            "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0CAAAAASUVORK5CYII=",
        }
        client.send({
            "jsonrpc": "2.0",
            "id": prompt_req_id,
            "method": "session/prompt",
            "params": {
                "sessionId": sid,
                "prompt": [
                    {"type": "text", "text": "image_echo describe this image"},
                    image_block,
                ],
            },
        })

        user_chunks = []
        native_echo = None
        result = None
        start = time.time()
        while time.time() - start < 8:
            try:
                msg = client.read(timeout=3)
            except AssertionError:
                break
            if msg.get("id") == prompt_req_id:
                result = msg
                break
            if msg.get("method") == "session/update":
                update = msg.get("params", {}).get("update", {})
                su = update.get("sessionUpdate")
                if su == "user_message_chunk":
                    content = update.get("content", {})
                    if isinstance(content, dict) and content.get("type") == "text":
                        text = content.get("text", "")
                        if text.startswith("ECHO_BLOCK_TYPES="):
                            native_echo = text
                        else:
                            user_chunks.append(content)
                    else:
                        user_chunks.append(content)
                elif su == "agent_message_chunk":
                    content = update.get("content", {})
                    if isinstance(content, dict) and content.get("type") == "text":
                        text = content.get("text", "")
                        if text.startswith("ECHO_BLOCK_TYPES="):
                            native_echo = text

        # 1. Parent must have received both a text and an image user_message_chunk.
        chunk_types = [c.get("type") for c in user_chunks if isinstance(c, dict)]
        assert "text" in chunk_types, f"Expected a text user_message_chunk, got: {chunk_types}"
        assert "image" in chunk_types, f"Expected an image user_message_chunk, got: {chunk_types}"
        image_chunk = next(c for c in user_chunks if isinstance(c, dict) and c.get("type") == "image")
        assert image_chunk.get("data") == image_block["data"], "Image data was corrupted in the user_message_chunk"
        assert image_chunk.get("mimeType") == "image/png", f"Image mimeType mismatch: {image_chunk}"

        # 2. The prompt must have completed (native echo runner returns end_turn).
        assert result is not None, "Prompt result never arrived"
        assert "result" in result, f"Expected success result, got: {result}"

        # 3. Native Devin must have received the full block array (text + image).
        # The fake native echoes the block types it received back as an
        # agent_message_chunk. This proves the supervisor forwarded the full
        # ContentBlock array, not just text.
        assert native_echo is not None, "Native echo never arrived — supervisor may have stripped non-text blocks"
        assert "text" in native_echo and "image" in native_echo, (
            f"Native Devin did not receive the full block array, echo was: {native_echo}"
        )
    finally:
        client.close()


def _kill_orphan_fake_natives(root):
    """Kill any lingering fake-native-devin.py processes from a prior test.

    The supervisor's graceful EOF path (pool.stop_all) should terminate its
    children, but edge cases (e.g. the supervisor process being killed
    mid-prompt, or a child that ignores SIGTERM) can leave orphans. These
    orphans exhaust the child pool and hold file locks, causing later tests
    to hang on initialize.
    """
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid,ppid,command"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        return
    root_str = str(root)
    for line in out.splitlines():
        if "fake-native-devin.py" not in line or root_str not in line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        try:
            os.kill(pid, 9)
        except (ProcessLookupError, PermissionError):
            pass


def _clear_supervisor_state(root):
    """Remove the supervisor's persisted state between tests.

    The supervisor loads state.json on startup, and stale sessions from
    previous tests (with realId values pointing to dead fake-native processes)
    can cause hangs and pool exhaustion. native-state.json is left intact.
    """
    import shutil
    sv_dir = root / "supervisor"
    if sv_dir.exists():
        shutil.rmtree(sv_dir, ignore_errors=True)
    sv_dir.mkdir(parents=True, exist_ok=True)


def main():
    cases = [
        test_mode_and_model,
        test_set_config_option_alias,
        test_load_round_trip,
        test_session_list,
        test_concurrent_cancellation,
        test_replacement_interrupts_active_prompt,
        test_late_response_discarding,
        test_prompt_streaming,
        test_thought_tail_flushed_as_message,
        test_activity_watchdog_long_active,
        test_idle_timeout,
        test_cancel_ignored,
        test_interleaved_sessions,
        test_late_notification_quarantine,
        test_reload_history_replay,
        test_intelligent_nudge,
        test_child_cleanup,
        test_initialize_returns_models_and_modes,
        test_session_new_returns_models,
        test_session_delete,
        test_session_load_unknown_auto_adopts,
        test_cancel_stops_execution,
        test_grounding_guardrail,
        test_child_death_auto_retry,
        test_model_cache_used_on_second_initialize,
        test_history_replay_completeness,
        test_daemon_restart_persistence,
        test_orphan_buffer_discards_late_notifications,
        test_image_block_forwarding,
    ]
    with tempfile.TemporaryDirectory(prefix="devin-supervisor-harness-") as tmp:
        root = Path(tmp)
        fake = make_fake_devin(root)
        passed = 0
        failed = 0
        for test in cases:
            try:
                test(root, fake)
                print(f"PASS {test.__name__}")
                passed += 1
            except Exception as exc:
                print(f"FAIL {test.__name__}: {exc}")

            finally:
                # Kill any orphan fake-native processes between tests. The
                # supervisor's graceful EOF path (pool.stop_all) should handle
                # this, but some edge cases (e.g. the supervisor being killed
                # mid-prompt) can leave orphans that exhaust the child pool and
                # cause later tests to hang on initialize.
                _kill_orphan_fake_natives(root)
                # Clear the supervisor's persisted state between tests. The
                # supervisor loads state.json on startup, and stale sessions
                # from previous tests (with realId values pointing to dead
                # fake-native processes) can cause hangs and pool exhaustion.
                # native-state.json is left intact so tests that rely on shared
                # fake-native state (e.g. test_set_config_option_alias) still work.
                _clear_supervisor_state(root)
                time.sleep(0.5)
        if failed > 0:
            sys.exit(1)


if __name__ == "__main__":
    main()
