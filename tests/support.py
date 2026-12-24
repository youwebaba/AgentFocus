"""Launch a fixture and exercise MCP framing with fixture-only approval."""

import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import agentfocus
from af_broker import BIN, Broker
from af_windows import ENUM, Refused, api, foreground, geometry, identity, u, windows


api(u, "SetWindowPos", W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int,
    C.c_int, C.c_int, W.UINT)
window_style = api(u, "GetWindowLongW", W.LONG, W.HWND, C.c_int)


def assert_background_stacking(hwnd, reference=None):
    assert not window_style(hwnd, -20) & 0x00000008, "Window has WS_EX_TOPMOST"
    if not reference or not reference[0] or reference != foreground():
        return
    ordered = []

    @ENUM
    def collect(window, _):
        if window in {hwnd, reference[0]}:
            ordered.append(window)
        return True

    u.EnumWindows(collect, 0)
    if len(ordered) == 2 and reference == foreground():
        assert ordered[0] == reference[0], "Fixture is stacked above the unrelated foreground window"


class Fixture:
    def __init__(self, exename="Fixture.exe", args=()):
        if exename not in {"Fixture.exe", "CanvasFixture.exe"}:
            raise ValueError("Only the two built-in fixtures may use the test consent fixture")
        self.exe = (BIN / exename).resolve(strict=True)
        self.args = tuple(args)
        self.pid = self.hwnd = None
        self.proc = None

    def __enter__(self):
        original = foreground()
        self.proc = subprocess.Popen([str(self.exe), *self.args], creationflags=subprocess.CREATE_NO_WINDOW)
        self.pid = self.proc.pid
        try:
            self.target = self._window()
            current = foreground()
            if current[1] == self.pid:
                raise RuntimeError("Fixture activation observed. Ending test.")
            if os.environ.get("AGENTFOCUS_TEST_STRICT_IDLE") == "1" and current != original:
                raise RuntimeError("Foreground changed during fixture startup in strict-idle mode")
            self.hwnd = self.target.hwnd
            return self
        except Exception:
            self.__exit__()
            raise

    def _window(self):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and self.proc.poll() is None:
            if foreground()[1] == self.pid:
                raise RuntimeError("Fixture activation observed. Ending test.")
            candidates = windows(pid=self.pid)
            if len(candidates) == 1:
                target = identity(candidates[0]["hwnd"], self.pid)
                if Path(target.exe) == self.exe:
                    return target
            time.sleep(0.03)
        raise RuntimeError(f"No eligible {self.exe.name} fixture window appeared")

    def __exit__(self, *_):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)

    def move(self, dx, dy):
        left, top, _, _ = geometry(self.hwnd).outer
        if not u.SetWindowPos(self.hwnd, None, left + dx, top + dy, 0, 0, 0x0015):
            raise RuntimeError("Fixture move failed")

    def resize(self, dx, dy):
        width, height, _ = geometry(self.hwnd).shape
        if not u.SetWindowPos(self.hwnd, None, 0, 0, width + dx, height + dy, 0x0016):
            raise RuntimeError("Fixture resize failed")


class FixtureConsent:
    def __init__(self, decision):
        self.decision = decision
        self.closed = False

    def revoked(self):
        return self.closed

    def close(self):
        self.closed = True


class Client:
    def __init__(self, fixture, decision="ALLOW"):
        self.fixture = fixture
        self.decision = decision
        self.guard = self.consent = None
        self.sequence = 0
        self.broker = Broker(consent_factory=self._consent)

    def _consent(self, target, scope, guard):
        fixture = self.fixture
        if (fixture.proc is None or fixture.proc.poll() is not None or target != fixture.target
                or target.pid != fixture.proc.pid or Path(target.exe) != fixture.exe):
            raise Refused("Test consent accepts only this test's freshly spawned exact fixture instance")
        if target != identity(fixture.hwnd, fixture.pid):
            raise Refused("Test fixture identity changed")
        self.guard = guard
        self.consent = FixtureConsent(self.decision)
        return self.consent

    def __enter__(self):
        server_in, client_out = os.pipe()
        client_in, server_out = os.pipe()
        self.write = os.fdopen(client_out, "w", encoding="utf-8", newline="\n")
        self.read = os.fdopen(client_in, "r", encoding="utf-8")
        self.thread = threading.Thread(target=self._serve, args=(server_in, server_out), daemon=True)
        self.thread.start()
        self.req("initialize", {
            "protocolVersion": "2025-11-25", "clientInfo": {"name": "fixture-tests", "version": "1"},
            "capabilities": {},
        })
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def _serve(self, server_in, server_out):
        with os.fdopen(server_in, "rb") as source, os.fdopen(
            server_out, "w", encoding="utf-8", newline="\n",
        ) as output:
            agentfocus.serve(source, output, self.broker)

    def eof(self):
        if not self.write.closed:
            self.write.close()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            raise RuntimeError("MCP server did not shut down after EOF")

    def __exit__(self, *_):
        try:
            self.eof()
        finally:
            self.read.close()
            self.broker.close()

    def send(self, message):
        self.write.write(json.dumps(message) + "\n")
        self.write.flush()

    def req(self, method, params=None):
        self.sequence += 1
        self.send({"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params or {}})
        response = json.loads(self.read.readline())
        assert response["id"] == self.sequence, response
        return response

    def tool(self, name, **args):
        response = self.req("tools/call", {"name": name, "arguments": args})
        return response.get("result", {"isError": True, "rpc_error": response.get("error")})

    def call(self, name, **args):
        result = self.tool(name, **args)
        assert not result.get("isError"), result
        return result["structuredContent"]

    def attach(self, scope="control"):
        return self.call("attach", hwnd=self.fixture.hwnd, pid=self.fixture.pid, scope=scope)

    def revoke(self):
        self.guard.signal()
