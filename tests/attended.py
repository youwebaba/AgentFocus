"""Exercise production MCP consent and revocation with a human and a disposable fixture."""

import argparse
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from af_windows import cursor, foreground, title
from tests.support import Fixture, assert_background_stacking

TEXT = "Permission verified"
REVOCATION = "Consent was revoked or closed"


class ToolRefused(RuntimeError):
    def __init__(self, name, result):
        items = result.get("content", ())
        detail = items[0].get("text", "") if items else ""
        self.name = name
        self.detail = detail
        super().__init__(f"Production MCP refused {name}")


class ProductionClient:
    def __init__(self, until, sample):
        self.until = until
        self.sample = sample
        self.sequence = 0
        self.replies = queue.Queue()

    def __enter__(self):
        self.process = subprocess.Popen(
            [sys.executable, "-E", "-B", str(ROOT / "agentfocus.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        return self

    def _read(self):
        try:
            for line in self.process.stdout:
                self.replies.put(json.loads(line))
        except (OSError, UnicodeError, ValueError):
            pass
        finally:
            self.replies.put(None)

    def __exit__(self, *_):
        try:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=3)
        finally:
            self.reader.join(timeout=1)
            self.process.stdout.close()

    def send(self, method, params, request_id=None):
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            payload["id"] = request_id
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()

    def request(self, method, params, timeout=8):
        self.sample()
        remaining = min(self.until - time.monotonic(), timeout)
        if remaining <= 0:
            raise TimeoutError("The attended test ended at its deadline")
        end = time.monotonic() + remaining
        self.sequence += 1
        self.send(method, params, self.sequence)
        while time.monotonic() < end:
            self.sample()
            try:
                reply = self.replies.get(timeout=min(0.08, max(0, end - time.monotonic())))
            except queue.Empty:
                continue
            if reply is None:
                raise RuntimeError("The production server exited before responding")
            if reply.get("id") != self.sequence or "result" not in reply:
                raise RuntimeError("Invalid production MCP reply")
            return reply["result"]
        raise TimeoutError("Timed out waiting for the production server")

    def tool(self, name, timeout=8, **args):
        result = self.request("tools/call", {"name": name, "arguments": args}, timeout)
        if result.get("isError"):
            raise ToolRefused(name, result)
        return result["structuredContent"]


def control(observation, name):
    matches = [item for item in observation["state"]["controls"] if item["name"] == name]
    if len(matches) != 1:
        raise RuntimeError("Expected a single matching fixture control")
    return matches[0]


def record_operation(report, name, response):
    actual = response["telemetry"]
    report["operation_telemetry"][name] = {
        key: actual[key] for key in ("focus_unchanged", "cursor_samples", "cursor_motion_observed")
    }


def attended(report, require_unrelated_switch=False):
    deadline = time.monotonic() + 120
    start_focus = foreground()
    last_focus = start_focus
    start_cursor = cursor()
    observed = report["desktop"]
    report["stage"] = "launch_fixture"
    with Fixture() as fixture:
        def sample():
            nonlocal last_focus
            actual = foreground()
            observed["samples"] += 1
            observed["foreground_change_observed"] |= actual != start_focus
            observed["fixture_foreground_observed"] |= actual[1] == fixture.pid
            if actual != last_focus and actual[0] and title(actual[0]) == "AgentFocus access":
                observed["consent_panel_foreground_observed"] = True
                raise RuntimeError("An AgentFocus permission panel entered the foreground")
            if actual != last_focus and actual[0] and actual[1] and actual[1] != fixture.pid:
                observed["unrelated_foreground_transitions"] += 1
            last_focus = actual
            observed["cursor_motion_observed"] |= cursor() != start_cursor
            assert_background_stacking(fixture.hwnd, start_focus)
            if observed["fixture_foreground_observed"]:
                raise RuntimeError("The private fixture entered the foreground")

        assert_background_stacking(fixture.hwnd, start_focus)
        sample()
        with ProductionClient(deadline, sample) as client:
            report["stage"] = "initialize"
            initialized = client.request("initialize", {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "attended-test", "version": "1"},
                "capabilities": {},
            })
            if initialized["serverInfo"]["name"] != "AgentFocus":
                raise RuntimeError("Unexpected MCP server")
            client.send("notifications/initialized", {})
            report["stage"] = "await_allow"
            print("Click Allow in the AgentFocus panel for AgentFocus Test Fixture. "
                  "You have up to 60 seconds.", flush=True)
            attached = client.tool("attach", timeout=65, hwnd=fixture.hwnd, pid=fixture.pid, scope="control")
            if (not attached.get("attached") or attached.get("scope") != "control"
                    or attached.get("pid") != fixture.pid or attached.get("hwnd") != fixture.hwnd):
                raise RuntimeError("Production MCP did not confirm the exact requested fixture attachment")
            report["human_approval_observed"] = True

            report["stage"] = "write_and_click"
            observed_frame = client.tool("inspect")
            edit = control(observed_frame, "Fixture input")
            if edit["value"] != "original":
                raise RuntimeError("The fixture input did not contain its expected original value")
            edited = client.tool("type", frame=observed_frame["frame"], id=edit["id"], text=TEXT)
            if not edited["verified"] or edited["value"] != TEXT:
                raise RuntimeError("Fixture edit readback did not match")
            record_operation(report, "type", edited)
            observed_frame = client.tool("inspect")
            b = control(observed_frame, "Apply fixture")["bounds"]
            clicked = client.tool("click", frame=observed_frame["frame"],
                                  x=int(b["x"] + b["width"] / 2), y=int(b["y"] + b["height"] / 2))
            if not clicked["invoked"]:
                raise RuntimeError("The apply button was not invoked")
            record_operation(report, "click", clicked)
            label = "Applied: " + TEXT
            control(client.tool("inspect"), label)
            report["label_readback"] = label

            report["stage"] = "await_revoke"
            before_revoke = observed["unrelated_foreground_transitions"]
            if require_unrelated_switch:
                print("Wait a few seconds, then switch to an unrelated app and leave it active briefly. "
                      "Return to the AgentFocus panel through its taskbar entry to revoke access.", flush=True)
            print("Verified the fixture now shows '" + label + "'. "
                  "Click Take over and revoke in the AgentFocus panel.", flush=True)
            while time.monotonic() < deadline:
                status = client.tool("status")
                if not status.get("attached"):
                    if status.get("reason") != REVOCATION:
                        raise RuntimeError("Attachment ended without the expected consent-panel revocation")
                    report["observed_detachment"] = REVOCATION
                    break
                if observed["unrelated_foreground_transitions"] > before_revoke:
                    report["attached_after_unrelated_switch"] = True
                time.sleep(0.2)
            else:
                raise TimeoutError("Timed out waiting for the user to revoke access")
            report["stage"] = "inspect_after_revocation"
            try:
                client.tool("inspect")
            except ToolRefused as error:
                if error.detail != "An approved attachment is required":
                    raise RuntimeError("MCP returned an unexpected post-revocation error") from error
                report["inspect_refused_after_revocation"] = True
            else:
                raise RuntimeError("Production MCP permitted inspection after revocation")
            sample()
            if require_unrelated_switch and not report["attached_after_unrelated_switch"]:
                raise RuntimeError("No active attachment was observed after an unrelated foreground switch")
            report["stage"] = "complete"
            report["result"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-attended", action="store_true", required=True)
    parser.add_argument("--require-unrelated-switch", action="store_true",
                        help="Require a human foreground switch while the attachment is active")
    args = parser.parse_args()
    report = {
        "mode": "production MCP with human consent for the disposable fixture",
        "result": "stopped",
        "human_approval_observed": False,
        "inspect_refused_after_revocation": False,
        "operation_telemetry": {},
        "attached_after_unrelated_switch": False,
        "desktop": {
            "samples": 0,
            "foreground_change_observed": False,
            "unrelated_foreground_transitions": 0,
            "fixture_foreground_observed": False,
            "consent_panel_foreground_observed": False,
            "cursor_motion_observed": False,
        },
    }
    started = time.monotonic()
    try:
        attended(report, args.require_unrelated_switch)
    except KeyboardInterrupt:
        report["end_reason"] = "User interrupted the test"
    except ToolRefused as error:
        safe_reasons = {"Consent was declined", "Consent expired", REVOCATION, "An approved attachment is required"}
        report["end_reason"] = error.detail if error.detail in safe_reasons else str(error)
    except TimeoutError as error:
        report["end_reason"] = str(error)
    except Exception as error:
        report["end_reason"] = str(error) if type(error) is RuntimeError else type(error).__name__
    finally:
        report["duration_seconds"] = round(time.monotonic() - started, 2)
        output = ROOT / "evidence" / "attended-031.json"
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2), flush=True)
    return int(report["result"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
