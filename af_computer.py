"""Session-level permission for independent background window brokers."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time

from af_broker import Broker, CONSENT_SECONDS, SAMPLE_SECONDS, launch
from af_windows import Event, Refused, UnknownOutcome


MAX_TARGETS = 4
PANEL_DECISIONS = ("ALLOW", "ALWAYS")
TARGET_ACTIONS = {"inspect", "screenshot", "click", "type", "double_click", "drag", "scroll"}
CLIENT_EXES = {"codex.exe", "chatgpt.exe"}


class ComputerConsent:
    def __init__(self, guard):
        self.decision = None
        self.process = launch("Consent.exe")
        self.pid = self.process.pid
        self.changed = threading.Condition()
        self.pending_targets = None
        self.closing = False
        self.failed = threading.Event()
        request = {"scope": "computer", "guard": guard.name,
                   "parent": os.getpid(), "client_pid": os.getppid()}
        self.writer = threading.Thread(target=self._write, args=(request,), daemon=True)
        self.reader = threading.Thread(target=self._read_decision, daemon=True)
        try:
            self.writer.start()
            self.reader.start()
        except Exception:
            self.close()
            raise

    def _send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def _write(self, request):
        try:
            self._send(request)
            while True:
                with self.changed:
                    self.changed.wait_for(lambda: self.closing or self.pending_targets is not None)
                    if self.closing:
                        return
                    targets, self.pending_targets = self.pending_targets, None
                self._send({"targets": targets})
        except (OSError, ValueError):
            self.failed.set()
        finally:
            try:
                self.process.stdin.close()
            except OSError:
                self.failed.set()

    def _read_decision(self):
        try:
            self.decision = self.process.stdout.readline(32).strip() or "DENY"
        except (OSError, UnicodeError, ValueError):
            self.decision = "DENY"

    def update(self, targets):
        with self.changed:
            if self.closing or self.failed.is_set():
                raise OSError("Computer Access panel connection closed")
            self.pending_targets = targets
            self.changed.notify()

    def revoked(self):
        return self.failed.is_set() or self.process.poll() is not None

    def close(self):
        with self.changed:
            self.closing = True
            self.changed.notify()
        try:
            # Let the panel finish any explicit revocation and saved-grant removal.
            self.process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait(timeout=2)
        finally:
            for thread in (self.writer, self.reader):
                if thread.ident is not None:
                    thread.join(timeout=0.2)
            if not self.reader.is_alive():
                self.process.stdout.close()
            if not self.writer.is_alive():
                self.process.stdin.close()
            self.process.stderr.close()


class ComputerGrant:
    """Own the grant and signal all registered native guards before cleanup."""

    def __init__(self):
        self.access_id = secrets.token_urlsafe(24)
        self.guard = Event("Local\\AgentFocus.Guard." + secrets.token_hex(24))
        self.panel = None
        self.approved = False
        self.remembered = False
        self.cancelled = False
        self.guards = {}
        self.claimed = set()
        self.lock = threading.RLock()

    def set_panel(self, panel):
        with self.lock:
            if self.revoked():
                return False
            self.panel = panel
            return True

    def _stop(self):
        if self.cancelled:
            return
        self.cancelled = True
        self.guard.signal()
        for guard in self.guards.values():
            guard.signal()

    def revoke(self):
        with self.lock:
            self._stop()

    def revoked(self):
        with self.lock:
            if not self.cancelled and (self.guard.revoked() or (self.panel and self.panel.revoked())):
                self._stop()
            return self.cancelled

    def require(self):
        with self.lock:
            if self.revoked() or not self.approved:
                raise Refused("An active Computer Access grant is required")

    def approve(self, decision):
        with self.lock:
            if self.revoked() or decision not in PANEL_DECISIONS:
                raise Refused("Computer Access was revoked or closed")
            self.approved = True
            self.remembered = decision == "ALWAYS"

    def _check_pid(self, pid):
        self.require()
        if pid in self.claimed:
            raise Refused("The user took over this process during the Computer Access grant")
        if pid in self.guards:
            raise Refused("This process already has a Computer Access target")

    def check_target(self, target):
        with self.lock:
            self._check_pid(target.pid)
            if (target.pid in {os.getpid(), os.getppid(), getattr(self.panel, "pid", None)}
                    or Path(target.exe).name.casefold() in CLIENT_EXES):
                raise Refused("The agent and permission panel cannot be Computer Access targets")

    def register(self, guard, pid):
        with self.lock:
            self._check_pid(pid)
            self.guards[pid] = guard

    def release(self, guard, pid, claimed):
        with self.lock:
            if self.guards.get(pid) is guard:
                del self.guards[pid]
            if claimed:
                self.claimed.add(pid)

    def close(self):
        with self.lock:
            self._stop()
            panel, self.panel = self.panel, None
            self.guard.close()
        if panel is not None:
            panel.close()


@dataclass
class Target:
    pid: int
    broker: Broker
    ready: bool = False


class ComputerBroker:
    def __init__(self, *, panel_factory=ComputerConsent, child_factory=Broker):
        self.panel_factory = panel_factory
        self.child_factory = child_factory
        self.window = Broker()
        self.window_pending = False
        self.grant = None
        self.targets = {}
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()

    def _publish(self, grant, rows):
        grant.require()
        try:
            grant.panel.update(rows)
        except (AttributeError, OSError, ValueError):
            grant.revoke()
            raise Refused("Unable to update the Computer Access panel") from None
        grant.require()

    def _rows(self):
        rows, retired = [], []
        for target_id, target in list(self.targets.items()):
            if not target.ready:
                continue
            row = target.broker.computer_target()
            if row is None:
                retired.append(self.targets.pop(target_id))
            else:
                rows.append(row)
        return rows, retired

    def _publish_targets(self, grant, force=False):
        rows, retired = self._rows()
        try:
            if retired or force:
                self._publish(grant, rows)
        finally:
            for target in retired:
                target.broker.close()

    def _monitor(self):
        while not self.stopped.wait(SAMPLE_SECONDS):
            with self.lock:
                grant = self.grant
                if not grant:
                    continue
                if not grant.revoked():
                    try:
                        if grant.approved:
                            self._publish_targets(grant)
                        continue
                    except Exception:
                        grant.revoke()
            self._end(grant)

    def _end(self, grant):
        if grant is None:
            return
        grant.revoke()
        with self.lock:
            if grant is not self.grant:
                return
            targets = list(self.targets.values())
            self.targets.clear()
            self.grant = None
        try:
            for target in targets:
                target.broker.close()
        finally:
            grant.close()

    def close(self):
        self.stopped.set()
        self._end(self.grant)
        self.window.close()

    def _request(self):
        with self.lock:
            if self.stopped.is_set():
                raise Refused("Client disconnected")
            if self.grant:
                raise Refused("Detach the current Computer Access grant before requesting permission")
            if self.window_pending or self.window.status()["attached"]:
                raise Refused("Detach the current window before requesting Computer Access")
            grant = ComputerGrant()
            self.grant = grant
        deadline = time.monotonic() + CONSENT_SECONDS
        try:
            if self.stopped.is_set():
                raise Refused("Client disconnected")
            try:
                panel = self.panel_factory(grant.guard)
            except Exception:
                raise Refused("Unable to show Windows Computer Access consent") from None
            if not grant.set_panel(panel):
                panel.close()
                raise Refused("Computer Access was revoked or closed")
            while time.monotonic() <= deadline:
                if self.stopped.is_set():
                    raise Refused("Client disconnected")
                decision = panel.decision
                if decision in PANEL_DECISIONS:
                    grant.approve(decision)
                    return self._status(grant)
                if decision is not None:
                    raise Refused("Computer Access was declined")
                if grant.revoked():
                    raise Refused("Computer Access was revoked or closed")
                self.stopped.wait(SAMPLE_SECONDS)
            raise Refused("Computer Access consent expired")
        except Exception:
            self._end(grant)
            raise

    def _status(self, grant):
        with self.lock:
            grant.require()
            targets = []
            for target_id, target in self.targets.items():
                if target.ready:
                    status = target.broker.dispatch("status", {})
                    if status["attached"]:
                        targets.append({**status, "target_id": target_id})
            self._publish_targets(grant)
            grant.require()
            return {"computer_access": True, "access_id": grant.access_id, "remembered": grant.remembered,
                    "targets": targets, "attached": bool(targets)}

    def _attach(self, grant, args):
        with self.lock:
            grant.require()
            if args.get("access_id") != grant.access_id:
                raise Refused("The current Computer Access grant ID is required")
            self._publish_targets(grant)
            pid = args["pid"]
            if any(target.pid == pid for target in self.targets.values()):
                raise Refused("This process already has a Computer Access target")
            if len(self.targets) >= MAX_TARGETS:
                raise Refused(f"Computer Access allows up to {MAX_TARGETS} concurrent targets")
            target_id = secrets.token_urlsafe(24)
            target = Target(pid, self.child_factory(authorization=grant))
            self.targets[target_id] = target
        try:
            result = target.broker.dispatch("attach", {key: value for key, value in args.items() if key != "access_id"})
            with self.lock:
                grant.require()
                target.ready = True
                self._publish_targets(grant, force=True)
                if target_id not in self.targets or not result["attached"]:
                    raise Refused("Computer Access target is no longer available")
                return {**result, "target_id": target_id}
        except Exception:
            with self.lock:
                self.targets.pop(target_id, None)
            target.broker.close()
            raise

    def _lookup(self, grant, target_id):
        grant.require()
        target = self.targets.get(target_id)
        if not target or not target.ready:
            raise Refused("A current Computer Access target ID is required")
        return target

    def _detach(self, grant, target_id):
        with self.lock:
            target = self._lookup(grant, target_id)
            self.targets.pop(target_id)
            result = target.broker.dispatch("detach", {})
            target.broker.close()
            self._publish_targets(grant, force=True)
            return {**result, "target_id": target_id}

    def _parallel(self, grant, operations):
        with self.lock:
            target_ids = [entry["arguments"]["target_id"] for entry in operations]
            if not 2 <= len(operations) <= MAX_TARGETS or len(set(target_ids)) != len(target_ids):
                raise Refused("Parallel operations require separate Computer Access targets")
            if any(entry["name"] not in TARGET_ACTIONS for entry in operations):
                raise Refused("Parallel operations require observation or mutation tools")
            targets = [self._lookup(grant, target_id) for target_id in target_ids]
            if any(target.broker.computer_target() is None for target in targets):
                raise Refused("Every parallel target must be attached")

        def run(target, operation):
            name, args = operation["name"], dict(operation["arguments"])
            result = {"target_id": args.pop("target_id"), "name": name}
            try:
                return {**result, "result": target.broker.dispatch(name, args)}
            except (Refused, UnknownOutcome) as error:
                return {**result, "error": str(error), "unknown": isinstance(error, UnknownOutcome)}
            except Exception:
                return {**result, "error": "Operation failed safely", "unknown": name not in {"inspect", "screenshot"}}

        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            return {"results": list(pool.map(run, targets, operations))}

    def dispatch(self, name, args):
        if name == "computer_access":
            return self._request()
        if name == "discover":
            return self.window.dispatch(name, args)
        with self.lock:
            grant = self.grant
            if grant is None:
                if "target_id" in args or "access_id" in args or name == "parallel":
                    raise Refused("An active Computer Access grant is required")
                if name == "attach":
                    if self.window_pending:
                        raise Refused("A window permission request is already pending")
                    self.window_pending = True
        if grant is None:
            try:
                return self.window.dispatch(name, args)
            finally:
                if name == "attach":
                    with self.lock:
                        self.window_pending = False
        if name == "attach":
            return self._attach(grant, args)
        if name == "parallel":
            return self._parallel(grant, args["operations"])
        if name == "detach":
            if "target_id" in args:
                return self._detach(grant, args["target_id"])
            self._end(grant)
            return self.window.status()
        if name == "status" and "target_id" not in args:
            if grant.revoked():
                self._end(grant)
                return self.window.status()
            return self._status(grant)
        with self.lock:
            target = self._lookup(grant, args.get("target_id"))
        result = target.broker.dispatch(name, {key: value for key, value in args.items() if key != "target_id"})
        return {**result, "target_id": args["target_id"]}
