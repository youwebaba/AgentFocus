"""Strict protocol and attachment lifecycle regression checks."""

import json
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from af_windows import BROKER_ROOT
from tests.support import Client, Fixture


class ProtocolTests(unittest.TestCase):
    def test_production_process_handshake_and_eof(self):
        path = BROKER_ROOT / "agentfocus.py"
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "clientInfo": {"name": "test", "version": "1"},
                "capabilities": {},
            }},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "inspect", "arguments": {},
            }},
        ]
        wire = "\n".join(map(json.dumps, messages)) + "\n" + '{"id":1,"id":2}\n'
        process = subprocess.run([sys.executable, str(path)], input=wire,
                                 text=True, capture_output=True, timeout=8, check=True)
        early, initialize, tools, inspect, duplicate = map(json.loads, process.stdout.splitlines())
        self.assertEqual(early["error"]["code"], -32002)
        self.assertEqual(initialize["result"]["serverInfo"]["name"], "AgentFocus")
        self.assertEqual({tool["name"] for tool in tools["result"]["tools"]}, {
            "discover", "computer_access", "attach", "status", "detach", "inspect", "screenshot",
            "click", "type", "double_click", "drag", "scroll", "parallel",
        })
        self.assertTrue(inspect["result"]["isError"])
        self.assertEqual(duplicate["error"]["code"], -32700)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(Fixture())
        self.client = self.enterContext(Client(self.fixture))

    def assert_refused(self, method, **args):
        response = self.client.tool(method, **args)
        self.assertTrue(response.get("isError"), response)
        return response

    def wait_detached(self, reason):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self.client.broker.attachment is not None:
            time.sleep(0.025)
        status = self.client.call("status")
        self.assertFalse(status["attached"], status)
        self.assertIn(reason, status["reason"])

    def test_strict_input_no_grant_or_mutation_bypass(self):
        for name, args in (
            ("attach", {"scope": "control", "hwnd": self.fixture.hwnd, "pid": self.fixture.pid, "approve": True}),
            ("attach", {"scope": "control", "hwnd": True, "pid": self.fixture.pid}),
            ("attach", {"scope": "admin", "hwnd": self.fixture.hwnd, "pid": self.fixture.pid}),
            ("discover", {"pid": 5.5}),
            ("discover", {}),
            ("discover", {"executable": r"C:\other\Fixture.exe"}),
            ("inspect", {"hwnd": self.fixture.hwnd}),
            ("screenshot", {"backend": "desktop"}),
            ("click", {"frame": "a" * 32, "x": True, "y": 12}),
            ("type", {"frame": "a" * 32, "text": "\x00"}),
            ("scroll", {"frame": "a" * 32, "x": 0, "y": 10, "delta": 0}),
            ("send_message", {"hwnd": self.fixture.hwnd, "message": 1}),
        ):
            with self.subTest(name=name, args=args):
                self.assertEqual(self.assert_refused(name, **args)["rpc_error"]["code"], -32602)
        self.assertIsNone(self.client.guard)
        self.assertFalse(self.client.call("status")["attached"])

    def test_denial_scope_and_exclusive_lock(self):
        self.client.decision = "DENY"
        self.assert_refused("attach", hwnd=self.fixture.hwnd, pid=self.fixture.pid, scope="control")
        self.assertFalse(self.client.call("status")["attached"])
        self.client.decision = "ALLOW"
        self.client.attach(scope="inspect")
        frame = self.client.call("inspect")["frame"]
        self.assert_refused("screenshot")
        self.assert_refused("click", frame=frame, x=15, y=34)
        with Client(self.fixture) as other:
            result = other.tool("attach", hwnd=self.fixture.hwnd, pid=self.fixture.pid, scope="inspect")
            self.assertTrue(result.get("isError"))
            self.assertIn("already has", result["content"][0]["text"])
            self.assertFalse(self.client.call("detach")["attached"])
            self.assertTrue(other.attach(scope="capture")["attached"])

    def test_signal_and_consent_exit_while_idle(self):
        self.client.attach()
        old = self.client.call("inspect")["frame"]
        self.client.revoke()
        self.wait_detached("revoked or closed")
        self.client.attach()
        self.assert_refused("click", frame=old, x=15, y=34)
        self.client.consent.close()
        self.wait_detached("revoked or closed")

    def test_pending_eof_revokes(self):
        self.client.decision = None
        self.client.send({
            "jsonrpc": "2.0", "id": 992, "method": "tools/call", "params": {
                "name": "attach", "arguments": {
                    "hwnd": self.fixture.hwnd, "pid": self.fixture.pid, "scope": "inspect",
                },
            },
        })
        deadline = time.monotonic() + 2
        while not self.client.guard and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(self.client.guard)
        self.client.eof()
        self.assertTrue(self.client.guard.revoked())
        self.assertTrue(self.client.consent.closed)

    def test_frame_and_attachment_expiration(self):
        self.client.attach()
        frame = self.client.call("inspect")["frame"]
        with self.client.broker.lock:
            self.client.broker.frame.expires = time.monotonic() - 1
        self.assertIn("expired", self.assert_refused("click", frame=frame, x=15, y=34)["content"][0]["text"])
        with self.client.broker.lock:
            self.client.broker.attachment.until = time.monotonic() - 1
        self.wait_detached("expired")

    def test_complete_session_eof(self):
        self.client.attach()
        self.client.eof()
        self.assertTrue(self.client.guard.revoked())
        self.assertTrue(self.client.consent.closed)

    def test_target_exit(self):
        self.client.attach()
        self.fixture.proc.terminate()
        self.fixture.proc.wait(timeout=3)
        self.wait_detached("Window closed")

    def test_same_process_foreground_takeover_observation(self):
        self.client.attach()
        with patch("af_broker.foreground", return_value=(9876, self.fixture.pid)):
            self.wait_detached("Target process entered")

    def test_unrelated_switch_during_real_observation(self):
        from af_windows import foreground

        self.client.attach()
        broker = self.client.broker
        native = broker._native
        original = foreground()
        unrelated_pid = (original[1] or 1) + 1
        if unrelated_pid == self.fixture.pid:
            unrelated_pid += 1
        changed = ((original[0] or 1) + 1, unrelated_pid)

        def observe(*args, **kwargs):
            with patch("af_broker.foreground", return_value=changed):
                return native(*args, **kwargs)

        with patch.object(broker, "_native", side_effect=observe):
            result = self.client.tool("inspect")
        self.assertFalse(result.get("isError"), result)
        telemetry = result["structuredContent"]["telemetry"]
        self.assertFalse(telemetry["focus_unchanged"])
        self.assertFalse(telemetry["target_foreground_observed"])
        self.assertFalse(telemetry["guard_revoked"])
        self.assertTrue(self.client.call("status")["attached"])

    def test_target_foreground_at_operation_start_only(self):
        self.client.attach()
        broker = self.client.broker
        with broker.lock:
            with patch("af_broker.foreground", side_effect=[
                (self.fixture.hwnd, self.fixture.pid), (9876, self.fixture.pid + 1),
            ]), patch.object(broker, "_native") as native:
                with self.assertRaisesRegex(RuntimeError, "Target process entered"):
                    broker.dispatch("inspect", {})
                native.assert_not_called()
        self.wait_detached("Target process entered")

    def test_transient_unknown_waits_before_native_dispatch(self):
        from af_windows import foreground

        original = foreground()
        self.client.attach()
        started = time.monotonic()

        def sample():
            if time.monotonic() - started < 0.08:
                return None, None
            return original

        with patch("af_broker.foreground", side_effect=sample):
            self.client.call("inspect")
        self.assertGreaterEqual(time.monotonic() - started, 0.08)
        self.assertTrue(self.client.call("status")["attached"])

    def test_sustained_unknown_detaches(self):
        self.client.attach()
        with patch("af_broker.foreground", return_value=(None, None)):
            self.wait_detached("ownership stayed unavailable")

    def test_foreground_watch_signal_detected_between_samples(self):
        self.client.attach()
        attached = self.client.broker.attachment
        attached.watch.activated.set()
        self.client.revoke()
        self.wait_detached("Target process entered")
