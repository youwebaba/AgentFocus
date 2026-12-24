"""Narrow cooperative adapter for this project's custom-drawn canvas fixture."""

import base64
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import time

import af_windows as win


_EXE = Path(__file__).resolve().parent / "bin" / "CanvasFixture.exe"
_CLASS = "AgentFocus.CanvasFixture"
_PROTOCOL = "AFC1"
_COPYDATA_ID = 0x41464331
_FLAGS = 0x0023  # SMTO_ERRORONEXIT | SMTO_ABORTIFHUNG | SMTO_BLOCK
_TIMEOUT_MS = 600
_FIELDS = {
    "click": {"x", "y"},
    "double_click": {"x", "y"},
    "drag": {"x", "y", "end_x", "end_y"},
    "scroll": {"x", "y", "delta"},
    "type": {"text"},
}


class _CopyData(C.Structure):
    _fields_ = [("id", C.c_size_t), ("count", W.DWORD), ("data", W.LPVOID)]


win.api(
    win.u, "SendMessageTimeoutW", W.LPARAM,
    W.HWND, W.UINT, W.WPARAM, W.LPARAM, W.UINT, W.UINT, C.POINTER(C.c_size_t),
)
win.api(win.u, "GetWindow", W.HWND, W.HWND, W.UINT)


def _require_background(identity):
    for attempt in range(7):
        foreground, pid = win.foreground()
        if foreground and pid:
            current = foreground
            for _ in range(32):
                if win.window_owner(current)[1] == identity.pid:
                    raise win.Refused("Target is foreground")
                current = win.u.GetWindow(current, 4)  # GW_OWNER
                if not current:
                    return
            break
        if attempt < 6:
            time.sleep(0.01)
    raise win.Refused("Foreground window ownership unavailable")


def _send(hwnd, message, wparam, lparam):
    result = C.c_size_t()
    if not win.u.SendMessageTimeoutW(
        hwnd, message, wparam, lparam, _FLAGS, _TIMEOUT_MS, C.byref(result)
    ):
        raise RuntimeError("Canvas did not respond within the message boundary")
    return result.value


def bind(identity):
    if identity.window_class == _CLASS and Path(identity.exe) == _EXE:
        return CanvasAdapter(identity)
    return None


class CanvasAdapter:
    def __init__(self, identity):
        self.identity = identity

    def _check(self):
        hwnd, pid = self.identity.hwnd, self.identity.pid
        if win.identity(hwnd, pid) != self.identity or win.u.IsIconic(hwnd):
            raise win.Refused("Canvas identity or visibility changed")

    def snapshot(self):
        self._check()
        buffer = C.create_unicode_buffer(4096)
        size = _send(self.identity.hwnd, 0x000D, len(buffer), C.addressof(buffer))
        self._check()
        if not 0 < size < len(buffer):
            raise RuntimeError("Canvas state is unavailable")
        fields = buffer.value.split("|")
        try:
            protocol, mode, revision, left, top, right, bottom, action, mx, my, tx, ty, toggle, zoom, encoded = fields
            if protocol != _PROTOCOL or mode not in {"normal", "ignore"} or toggle not in {"0", "1"}:
                raise ValueError
            state = {
                "revision": int(revision),
                "mode": mode,
                "bounds": [int(left), int(top), int(right), int(bottom)],
                "last_action": action,
                "marker": [int(mx), int(my)],
                "tile": [int(tx), int(ty)],
                "alternate": toggle == "1",
                "zoom": int(zoom),
                "text": base64.b64decode(encoded, validate=True).decode("utf-8"),
            }
        except ValueError as error:
            raise RuntimeError("Canvas state is malformed") from error
        if state["revision"] < 0 or action not in _FIELDS.keys() | {"none"}:
            raise RuntimeError("Canvas state is malformed")
        return state

    def mutate(self, action, args, expected_state, guard):
        if action not in _FIELDS or args.keys() != _FIELDS[action]:
            raise win.Refused("Canvas action or arguments are unsupported")
        coordinates = [args.get(field, 0) for field in ("x", "y", "end_x", "end_y", "delta")]
        if any(type(value) is not int or not -32768 <= value <= 32767 for value in coordinates):
            raise win.Refused("Canvas coordinates exceed the input limit")
        if action == "scroll" and (
            coordinates[-1] == 0 or abs(coordinates[-1]) > 1200 or coordinates[-1] % 120
        ):
            raise win.Refused("Canvas scroll delta must be a nonzero multiple of 120 within ±1200")
        string = args.get("text", "")
        try:
            units = len(string.encode("utf-16-le")) // 2
            encoded = base64.b64encode(string.encode("utf-8")).decode("ascii")
        except (AttributeError, UnicodeError) as error:
            raise win.Refused("Canvas text must be valid Unicode") from error
        if action == "type" and (not 0 < units <= 512 or "\x00" in string):
            raise win.Refused("Canvas text must contain 1 to 512 UTF-16 code units without NUL")
        if not isinstance(guard, str) or not guard or len(guard) > 120 or "|" in guard:
            raise win.Refused("Canvas session guard is invalid")

        hwnd = self.identity.hwnd
        _require_background(self.identity)
        self._check()
        try:
            before = self.snapshot()
        except RuntimeError as error:
            raise win.Refused("Canvas state could not be checked before dispatch") from error
        if before != expected_state or list(win.geometry(hwnd).outer) != before["bounds"]:
            raise win.Refused("Canvas geometry or state changed before dispatch")
        payload = "|".join(map(str, (
            _PROTOCOL, before["revision"], guard, 0, *before["bounds"],
            action, *coordinates, encoded,
        ))).encode("ascii")
        data = C.create_string_buffer(payload)
        request = _CopyData(_COPYDATA_ID, len(payload), C.addressof(data))

        _require_background(self.identity)
        self._check()
        try:
            response = _send(hwnd, 0x004A, 0, C.addressof(request))
        except RuntimeError as error:
            raise win.UnknownOutcome("Canvas command delivery is uncertain") from error
        if response in {2, 3, 4}:
            raise win.Refused({
                2: "Canvas rejected coordinates or action arguments",
                3: "Canvas state, geometry or foreground changed before commit",
                4: "Canvas guard was revoked or unavailable before commit",
            }[response])

        try:
            after = self.snapshot()
            _require_background(self.identity)
        except RuntimeError as error:
            raise win.UnknownOutcome("Canvas result could not be read back") from error
        expected = before | {"revision": before["revision"] + 1, "last_action": action}
        if action == "click":
            expected["marker"] = coordinates[:2]
        elif action == "double_click":
            expected["alternate"] = not before["alternate"]
        elif action == "drag":
            expected["tile"] = coordinates[2:4]
        elif action == "scroll":
            expected["zoom"] = max(8, min(50, before["zoom"] + coordinates[-1] // 30))
        else:
            expected["text"] = string
        if response != 1 or after != expected:
            raise win.UnknownOutcome("Canvas did not independently confirm the requested update")
        return {"verified": True, "state": after}
