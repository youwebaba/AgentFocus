"""Test Computer Access orchestration without opening real windows."""

from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time
import unittest
from unittest.mock import patch

from af_broker import Broker
from af_computer import ComputerBroker
from af_windows import Geometry, Identity, Refused, UnknownOutcome


class Panel:
    def __init__(self, guard, decision):
        self.guard = guard
        self.decision = decision
        self.closed = threading.Event()
        self.targets = []

    def update(self, rows):
        self.targets = rows

    def revoked(self):
        return self.closed.is_set()

    def close(self):
        self.closed.set()


class Watch:
    def __init__(self, pid, guard):
        self.activated = threading.Event()

    def close(self):
        pass


class WindowBroker(Broker):
    def _native(self, attached, shape, action, mutation=False, **args):
        if action == "inspect":
            return {"width": shape[0], "height": shape[1], "controls": [], "pid": attached.target.pid}
        return {"pid": attached.target.pid}


class ComputerTests(unittest.TestCase):
    def setUp(self):
        self.current = (200, 20)
        self.identities = {pid: Identity(pid + 100, pid, 1000 + pid, 5, "MockWindow", "Mock.exe")
                           for pid in range(101, 106)}
        self.geometry = Geometry((0, 0, 128, 128), 96, (0, 0, 128, 128))
        self.enterContext(patch("af_broker.identity", side_effect=self.identity))
        self.enterContext(patch("af_broker.foreground", side_effect=lambda: self.current))
        self.enterContext(patch("af_broker.cursor", return_value=(0, 0)))
        self.enterContext(patch("af_broker.geometry", return_value=self.geometry))
        self.enterContext(patch("af_broker.ForegroundWatch", Watch))
        self.decision = "ALLOW"
        self.panels = []
        self.panel_ready = threading.Event()
        self.broker = ComputerBroker(panel_factory=self.panel, child_factory=WindowBroker)
        self.addCleanup(self.broker.close)

    def identity(self, hwnd, pid):
        target = self.identities.get(pid)
        if target is None or target.hwnd != hwnd:
            raise Refused("Window closed or unavailable")
        return target

    def panel(self, guard):
        panel = Panel(guard, self.decision)
        self.panels.append(panel)
        self.panel_ready.set()
        return panel

    def open_access(self):
        result = self.broker.dispatch("computer_access", {})
        self.access_id = result["access_id"]
        self.assertEqual(len(self.access_id), 32)
        return result

    def attach(self, pid=101, **overrides):
        args = {"hwnd": self.identities[pid].hwnd, "pid": pid, "scope": "control", "access_id": self.access_id}
        return self.broker.dispatch("attach", {**args, **overrides})

    def wait_for(self, condition):
        deadline = time.monotonic() + 2
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_withheld_or_expired_approval_cannot_attach(self):
        for decision, reason in (("DENY", "declined"), (None, "expired")):
            with self.subTest(decision=decision), patch("af_computer.CONSENT_SECONDS", 0.08):
                self.decision = decision
                with self.assertRaisesRegex(Refused, reason):
                    self.open_access()
                self.assertTrue(self.panels[-1].closed.wait(1))
                self.access_id = "a" * 32
                with self.assertRaisesRegex(Refused, "active Computer Access"):
                    self.attach()
                self.assertFalse(self.broker.dispatch("status", {})["attached"])

    def test_approval_reuses_one_panel_and_limits_targets(self):
        self.decision = "ALWAYS"
        self.assertTrue(self.open_access()["remembered"])
        with self.assertRaisesRegex(Refused, "current Computer Access grant ID"):
            self.broker.dispatch("attach", {"hwnd": 201, "pid": 101, "scope": "control"})
        ids = [self.attach(pid)["target_id"] for pid in range(101, 105)]
        self.assertEqual(len(set(ids)), 4)
        with self.assertRaisesRegex(Refused, "already has"):
            self.attach()
        with self.assertRaisesRegex(Refused, "up to 4"):
            self.attach(105)
        self.assertEqual(len(self.panels), 1)
        self.assertEqual([row["pid"] for row in self.panels[0].targets], [101, 102, 103, 104])
        self.assertTrue(all(row["expires_in_seconds"] is None
                            for row in self.broker.dispatch("status", {})["targets"]))
        self.assertFalse(self.broker.dispatch("detach", {"target_id": ids[0]})["attached"])
        with self.assertRaisesRegex(Refused, "current Computer Access target ID"):
            self.broker.dispatch("inspect", {"target_id": ids[0]})
        self.assertNotEqual(self.attach(105)["target_id"], ids[0])
        self.assertFalse(self.broker.dispatch("detach", {})["attached"])
        with self.assertRaisesRegex(Refused, "active Computer Access"):
            self.attach()

    def test_independent_frames_and_unrelated_foreground_changes(self):
        self.open_access()
        first, second = [self.attach(pid)["target_id"] for pid in (101, 102)]
        first_frame = self.broker.dispatch("inspect", {"target_id": first})["frame"]
        second_frame = self.broker.dispatch("inspect", {"target_id": second})["frame"]
        with self.assertRaisesRegex(Refused, "Frame token is invalid"):
            self.broker.dispatch("click", {"target_id": second, "frame": first_frame, "x": 1, "y": 1})
        self.current = (999, 200)
        for target_id, frame, pid in ((first, first_frame, 101), (second, second_frame, 102)):
            result = self.broker.dispatch("click", {"target_id": target_id, "frame": frame, "x": 1, "y": 1})
            self.assertEqual(result["pid"], pid)
            self.assertFalse(result["telemetry"]["target_foreground_observed"])
        with self.assertRaisesRegex(Refused, "current Computer Access target ID"):
            self.broker.dispatch("inspect", {})

    def test_one_foreground_takeover_preserves_other_targets(self):
        self.open_access()
        first, second = [self.attach(pid)["target_id"] for pid in (101, 102)]
        child = self.broker.targets[first].broker
        attached = child.attachment
        attached.watch.activated.set()
        attached.guard.signal()
        self.wait_for(lambda: first not in self.broker.targets)
        with self.assertRaisesRegex(Refused, "user took over"):
            self.attach()
        self.assertEqual(self.broker.dispatch("inspect", {"target_id": second})["state"]["pid"], 102)
        self.assertEqual([row["pid"] for row in self.panels[0].targets], [102])

    def test_panel_exit_signals_every_guard_and_disallows_stale_ids(self):
        self.open_access()
        first, second = [self.attach(pid)["target_id"] for pid in (101, 102)]
        guards = [self.broker.targets[token].broker.attachment.guard for token in (first, second)]
        self.panels[0].close()
        self.wait_for(lambda: self.broker.grant is None)
        self.assertTrue(all(guard.revoked() for guard in guards))
        self.assertFalse(self.broker.dispatch("status", {})["attached"])
        with self.assertRaisesRegex(Refused, "active Computer Access"):
            self.broker.dispatch("inspect", {"target_id": second})

    def test_client_disconnect_stops_pending_approval(self):
        self.decision = None
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.open_access)
            self.assertTrue(self.panel_ready.wait(1))
            self.broker.close()
            with self.assertRaisesRegex(Refused, "disconnected|revoked"):
                result.result(timeout=2)
        self.assertTrue(self.panels[0].closed.wait(1))
        self.assertTrue(self.panels[0].guard.revoked())

    def test_shared_exclusive_window_lock_with_standalone_broker(self):
        self.open_access()
        self.attach()
        standalone = Broker()
        try:
            with self.assertRaisesRegex(Refused, "already has"):
                standalone.attach(201, 101, "control")
        finally:
            standalone.close()

    def test_foreground_and_client_process_cannot_attach(self):
        self.open_access()
        self.current = (201, 101)
        with self.assertRaisesRegex(Refused, "background"):
            self.attach()
        client_pid = os.getppid()
        self.identities[client_pid] = Identity(209, client_pid, 1234, 5, "MockWindow", "Mock.exe")
        with self.assertRaisesRegex(Refused, "agent and permission panel"):
            self.attach(client_pid)

    def test_parallel_preflight_starts_nothing_for_invalid_or_duplicate_target(self):
        self.open_access()
        first = self.attach()["target_id"]
        for second in (first, "a" * 32):
            operations = [{"name": "inspect", "arguments": {"target_id": token}} for token in (first, second)]
            child = self.broker.targets[first].broker
            with patch.object(child, "dispatch", wraps=child.dispatch) as call:
                with self.assertRaises(Refused):
                    self.broker.dispatch("parallel", {"operations": operations})
                call.assert_not_called()

    def test_parallel_starts_both_then_global_revoke_blocks_results(self):
        self.open_access()
        target_ids = [self.attach(pid)["target_id"] for pid in (101, 102)]
        targets = [self.broker.targets[token].broker for token in target_ids]
        entered = threading.Barrier(3, timeout=2)
        release = threading.Event()

        def block(attached, *args):
            entered.wait()
            if not release.wait(2):
                raise RuntimeError("Test operation was not released")
            return {"pid": attached.target.pid}, {}

        operations = [{"name": "inspect", "arguments": {"target_id": token}} for token in target_ids]
        guards = [target.attachment.guard for target in targets]
        with patch.object(WindowBroker, "_state", side_effect=block), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.broker.dispatch, "parallel", {"operations": operations})
            try:
                entered.wait()
                self.panels[0].guard.signal()
                self.wait_for(lambda: all(guard.revoked() for guard in guards))
            finally:
                release.set()
            results = pending.result(timeout=2)["results"]
        self.assertEqual([row["target_id"] for row in results], target_ids)
        self.assertTrue(all("error" in row and not row["unknown"] for row in results))

    def test_parallel_unknown_outcome_leaves_other_target_available(self):
        self.open_access()
        first, second = [self.attach(pid)["target_id"] for pid in (101, 102)]
        frame = self.broker.dispatch("inspect", {"target_id": first})["frame"]
        child = self.broker.targets[first].broker
        native = child._native

        def fail_mutation(attached, shape, action, *args, **kwargs):
            if action == "click_at":
                raise UnknownOutcome("Test mutation result was lost")
            return native(attached, shape, action, *args, **kwargs)

        operations = [
            {"name": "click", "arguments": {"target_id": first, "frame": frame, "x": 1, "y": 1}},
            {"name": "inspect", "arguments": {"target_id": second}},
        ]
        with patch.object(child, "_native", side_effect=fail_mutation) as call:
            uncertain, successful = self.broker.dispatch("parallel", {"operations": operations})["results"]
            self.assertEqual(sum(call_args.args[2] == "click_at" for call_args in call.call_args_list), 1)
        self.assertTrue(uncertain["unknown"])
        self.assertIn("Test mutation result was lost", uncertain["error"])
        self.assertEqual(successful["result"]["state"]["pid"], 102)
        self.assertEqual(self.broker.dispatch("inspect", {"target_id": second})["state"]["pid"], 102)
