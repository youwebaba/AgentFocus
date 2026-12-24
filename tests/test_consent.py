"""Exercise the real permission window only against AgentFocus's disposable fixture."""

import argparse
import ctypes
import ctypes.wintypes as w
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from af_windows import api, foreground, geometry, window_owner
from tests.support import assert_background_stacking

USER = ctypes.WinDLL("user32", use_last_error=True)
KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
CALLBACK = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
api(USER, "EnumChildWindows", w.BOOL, w.HWND, CALLBACK, w.LPARAM)
api(USER, "GetClassNameW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
api(USER, "SetThreadDpiAwarenessContext", w.HANDLE, w.HANDLE)

USER.GetForegroundWindow.restype = w.HWND
USER.EnumWindows.argtypes = [CALLBACK, w.LPARAM]
USER.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
USER.IsWindowVisible.argtypes = [w.HWND]
USER.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
USER.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
KERNEL.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
KERNEL.OpenProcess.restype = w.HANDLE
KERNEL.CloseHandle.argtypes = [w.HANDLE]
KERNEL.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
KERNEL.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
KERNEL.CreateEventW.restype = w.HANDLE
KERNEL.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
KERNEL.WaitForSingleObject.restype = w.DWORD


def wait_for_window(process, title):
    found = []

    @CALLBACK
    def visit(hwnd, _):
        owner = w.DWORD()
        USER.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == process.pid and USER.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(128)
            USER.GetWindowTextW(hwnd, name, len(name))
            if name.value == title:
                found.append(hwnd)
        return True

    limit = time.monotonic() + 5
    while not found:
        if process.poll() is not None:
            raise AssertionError(("Fixture or permission panel exited before showing", process.communicate()))
        if time.monotonic() >= limit:
            raise AssertionError("Fixture or permission panel did not show")
        USER.EnumWindows(visit, 0)
        time.sleep(0.03)
    return found[0]


def creation_time(pid):
    process = KERNEL.OpenProcess(0x1000, False, pid)
    assert process
    try:
        fields = [w.FILETIME() for _ in range(4)]
        assert KERNEL.GetProcessTimes(process, *(ctypes.byref(field) for field in fields))
        return fields[0].dwHighDateTime << 32 | fields[0].dwLowDateTime
    finally:
        KERNEL.CloseHandle(process)


def stop(process):
    if process and process.poll() is None:
        process.terminate()
        process.wait(timeout=5)


def capture_owned(process, hwnd, guard):
    from PIL import Image

    if process.poll() is not None or window_owner(hwnd)[1] != process.pid:
        raise AssertionError("Capture target is not the owned live helper")
    geo = geometry(hwnd)
    left, top, right, bottom = geo.extended
    with tempfile.TemporaryDirectory(prefix="AgentFocus-live-") as directory:
        path = Path(directory) / "frame.bmp"
        subprocess.run([str(ROOT / "bin" / "CaptureWgc.exe"), str(hwnd), str(process.pid),
                        str(path), str(creation_time(process.pid)), guard],
                       creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True,
                       timeout=12, check=True)
        with Image.open(path, formats=["BMP"]) as raw:
            image = raw.convert("RGB")
    assert image.size == (right - left, bottom - top), "Frame size disagrees with DWM bounds"
    return image, (left, top)


def button_rendering(image, origin, hwnd, minimum):
    rects = []

    @CALLBACK
    def visit(child, _):
        kind = ctypes.create_unicode_buffer(128)
        USER.GetClassNameW(child, kind, len(kind))
        if "button" in kind.value.casefold() and USER.IsWindowVisible(child):
            child_rect = w.RECT()
            if USER.GetWindowRect(child, ctypes.byref(child_rect)):
                rects.append(child_rect)
        return True

    api(USER, "GetWindowRect", w.BOOL, w.HWND, ctypes.POINTER(w.RECT))
    previous = USER.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        USER.EnumChildWindows(hwnd, visit, 0)
    finally:
        USER.SetThreadDpiAwarenessContext(previous)
    assert len(rects) >= minimum, "Expected visible button HWNDs"
    left, top = origin
    for rect in rects:
        box = (rect.left - left, rect.top - top, rect.right - left, rect.bottom - top)
        x0, y0, x1, y1 = box
        assert 0 <= x0 < x1 <= image.width and 0 <= y0 < y1 <= image.height
        button = image.crop(box)
        near_black = lambda rgb: max(rgb) <= 35
        pixels = button.get_flattened_data() if hasattr(button, "get_flattened_data") else button.getdata()
        dark = sum(map(near_black, pixels))
        assert dark < button.width * button.height * 0.08, "Button contains a near-black rectangle"
        inset = max(1, round(min(button.size) * 0.08))
        corners = [(x, y) for x in (inset, button.width - 1 - inset)
                   for y in (inset, button.height - 1 - inset)]
        assert not any(near_black(button.getpixel(point)) for point in corners), "Near-black button corner"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-live", action="store_true", help="Capture and check the owned fixture and pending panel with WGC")
    args = parser.parse_args()
    reference = foreground()
    foreground_start = USER.GetForegroundWindow()
    app = ROOT / "bin" / "Fixture.exe"
    fixture = subprocess.Popen([str(app)], creationflags=subprocess.CREATE_NO_WINDOW)
    panel = None
    name = "Local\\AgentFocus.Guard." + secrets.token_hex(24)
    guard = KERNEL.CreateEventW(None, True, False, name)
    try:
        assert guard
        hwnd = wait_for_window(fixture, "AgentFocus Test Fixture")
        request = {
            "hwnd": hwnd,
            "pid": fixture.pid,
            "created": creation_time(fixture.pid),
            "app": str(app),
            "title": "AgentFocus Test Fixture (permission close test)",
            "scope": "control",
            "guard": name,
            "parent": os.getpid(),
        }
        panel = subprocess.Popen(
            [str(ROOT / "bin" / "Consent.exe")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        panel.stdin.write(json.dumps(request) + "\n")
        panel.stdin.flush()
        panel_hwnd = wait_for_window(panel, "AgentFocus access")
        failures = []
        if args.capture_live:
            for process, window, name, minimum in (
                (fixture, hwnd, "fixture", 2), (panel, panel_hwnd, "consent", 3),
            ):
                try:
                    image, origin = capture_owned(process, window, request["guard"])
                    evidence = ROOT / "evidence"
                    evidence.mkdir(exist_ok=True)
                    # The full panel includes the real executable path. Publish only the lower button row.
                    approved_view = (image.crop((0, 3 * image.height // 4, image.width, image.height))
                                     if name == "consent" else image)
                    approved_view.save(evidence / f"{name}-live-031.png")
                    button_rendering(image, origin, window, minimum)
                except (AssertionError, ValueError, subprocess.SubprocessError) as error:
                    failures.append(f"{name} rendering: {error}" if isinstance(error, AssertionError)
                                    else f"{name} rendering: {type(error).__name__}")
        for window, baseline in ((hwnd, reference), (panel_hwnd, None)):
            try:
                assert_background_stacking(window, baseline)
            except AssertionError as error:
                failures.append(str(error))
        foreground_switch_observed = False
        for _ in range(8):
            current = USER.GetForegroundWindow()
            assert current not in (hwnd, panel_hwnd), "The fixture or permission panel took foreground"
            foreground_switch_observed |= current != foreground_start
            time.sleep(0.025)
        assert KERNEL.WaitForSingleObject(guard, 0) == 258, "Guard signaled before closing"
        assert USER.PostMessageW(panel_hwnd, 0x0010, 0, 0), "Could not close the test panel"
        out, err = panel.communicate(timeout=5)
        assert panel.returncode == 0, err
        assert out.strip() == "DENY", (out, err)
        assert KERNEL.WaitForSingleObject(guard, 0) == 0, "Closing did not signal the guard"
        assert USER.GetForegroundWindow() not in (hwnd, panel_hwnd), "The fixture or panel took foreground"
        assert not failures, "; ".join(failures)
        print("PASS: the fixture and permission panel stayed out of the foreground; "
              f"close returned DENY and signaled revocation (unrelated foreground switch observed: {foreground_switch_observed}).")
    finally:
        stop(panel)
        stop(fixture)
        if guard:
            KERNEL.CloseHandle(guard)


if __name__ == "__main__":
    main()
