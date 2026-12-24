"""MCP integration checks against owned, nonactivating custom-drawn fixtures."""

import base64
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import io
import os
from pathlib import Path
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image

import af_canvas
import af_windows as win
from tests.support import Client, Fixture


win.api(win.u, "GetWindowLongPtrW", W.LPARAM, W.HWND, C.c_int)
win.api(win.u, "SetWindowPos", W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)
_MONITOR_ENUM = C.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, C.POINTER(W.RECT), W.LPARAM)


class _MonitorInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("monitor", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


win.api(win.u, "EnumDisplayMonitors", W.BOOL, W.HDC, C.POINTER(W.RECT), _MONITOR_ENUM, W.LPARAM)
win.api(win.u, "GetMonitorInfoW", W.BOOL, W.HMONITOR, C.POINTER(_MonitorInfo))
win.api(win.u, "MonitorFromWindow", W.HMONITOR, W.HWND, W.DWORD)

TILE = (155, 127)
BLUE = (15, 121, 128)
ORANGE = (173, 106, 58)
YELLOW = (109, 65, 153)
CANVAS = (236, 237, 239)
COVER = (229, 43, 100)
STRICT_IDLE = os.environ.get('AGENTFOCUS_TEST_STRICT_IDLE') == '1'


def _move(hwnd, x, y, width, height):
    context = win.u.SetThreadDpiAwarenessContext(C.c_void_p(-4))
    try:
        assert win.u.SetWindowPos(hwnd, None, x, y, width, height, 0x0014)  # NOACTIVATE | NOZORDER
    finally:
        win.u.SetThreadDpiAwarenessContext(context)


def _work_areas():
    monitors = []

    @_MONITOR_ENUM
    def collect(monitor, _, _bounds, _data):
        info = _MonitorInfo(size=C.sizeof(_MonitorInfo))
        if not win.u.GetMonitorInfoW(monitor, C.byref(info)):
            return False
        work = info.work
        monitors.append((monitor, (work.left, work.top, work.right, work.bottom)))
        return True

    with _physical_pixels():
        assert win.u.EnumDisplayMonitors(None, None, collect, 0)
    return monitors


@contextmanager
def _cover(hwnd):
    left, top, right, bottom = win.geometry(hwnd).outer
    args = ["--cover", str(left - 8), str(top - 8), str(right - left + 16), str(bottom - top + 16)]
    with Fixture(exename="CanvasFixture.exe", args=args) as cover:
        expected_left, expected_top, expected_right, expected_bottom = win.geometry(cover.hwnd).outer
        assert expected_left < left < right < expected_right
        assert expected_top < top < bottom < expected_bottom
        assert cover.target.window_class == "AgentFocus.CanvasCover"
        assert win.identity(cover.hwnd, cover.pid) == cover.target
        assert win.u.SetWindowPos(hwnd, cover.hwnd, 0, 0, 0, 0, 0x0013)  # NOACTIVATE | NOMOVE | NOSIZE

        def verify_order():
            assert win.u.IsWindowVisible(hwnd) and win.u.IsWindowVisible(cover.hwnd)
            assert not win.u.GetWindowLongPtrW(hwnd, -20) & 8  # GWL_EXSTYLE, WS_EX_TOPMOST
            assert not win.u.GetWindowLongPtrW(cover.hwnd, -20) & 8
            current = win.u.GetWindow(hwnd, 3)  # GW_HWNDPREV: move upward through Z-order
            visited = set()
            while current and current not in visited and current != cover.hwnd:
                visited.add(current)
                current = win.u.GetWindow(current, 3)
            assert current == cover.hwnd, "Owned cover is not above the canvas"

        verify_order()
        with Client(cover) as cover_client:
            cover_client.attach(scope="capture")
            frame, image = _capture(cover_client)
            point = (left + TILE[0] - expected_left, top + TILE[1] - expected_top)
            assert image.getpixel(_relative(frame, point)) == COVER
            assert image.getpixel(_relative(frame, (12, 12))) == (255, 255, 255)
        verify_order()
        yield verify_order


@contextmanager
def _physical_pixels():
    previous = win.u.SetThreadDpiAwarenessContext(C.c_void_p(-4))
    assert previous
    try:
        yield
    finally:
        win.u.SetThreadDpiAwarenessContext(previous)


def _capture(client, verify_order=None):
    if verify_order is not None:
        verify_order()
    result = client.tool("screenshot", backend="wgc")
    assert not result.get("isError"), result
    encoded = next(block["data"] for block in result["content"] if block.get("type") == "image")
    frame = result["structuredContent"]
    _assert_background_telemetry(frame)
    image = Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGB")
    if verify_order is not None:
        verify_order()
    return frame, image


def _relative(frame, point):
    geometry = frame["geometry"]
    return point[0] - geometry["outer_offset_x"], point[1] - geometry["outer_offset_y"]


def _assert_background_telemetry(result):
    observed = result["telemetry"]
    assert not observed["target_foreground_observed"]
    assert not observed["guard_revoked"]
    assert observed["cursor_samples"] >= 2
    assert observed["unrelated_foreground_switches"] >= 0
    if STRICT_IDLE:
        assert observed["focus_unchanged"]
        assert observed["foreground_before"] == observed["foreground_after"]
        assert not observed["cursor_motion_observed"]
        assert observed["cursor_before"] == observed["cursor_after"]


class CanvasMcpChecks(unittest.TestCase):
    def _attach(self, client, fixture):
        discovered = client.call("discover", executable="CanvasFixture.exe")
        self.assertTrue(any(row["hwnd"] == fixture.hwnd for row in discovered["windows"]))
        attached = client.attach()
        self.assertEqual(attached["backend"], "canvas_fixture")

    def _error(self, client, name, reason, **arguments):
        result = client.tool(name, **arguments)
        self.assertTrue(result.get("isError"), result)
        self.assertIn(reason.lower(), str(result).lower())

    def test_obscured_capture_and_actions_with_independent_readback(self):
        foreground, cursor = win.foreground(), win.cursor()
        with Fixture(exename="CanvasFixture.exe") as fixture, Client(fixture) as client:
            self._attach(client, fixture)
            with _cover(fixture.hwnd) as verify_order:
                before, before_image = _capture(client, verify_order)
                self.assertEqual(before_image.getpixel(_relative(before, TILE)), BLUE)

                click_point = (315, 111)
                x, y = _relative(before, click_point)
                result = client.call("click", frame=before["frame"], x=x, y=y)
                _assert_background_telemetry(result)
                self.assertTrue(result["verified"])
                self.assertEqual(result["state"]["marker"], list(click_point))

                clicked, clicked_image = _capture(client, verify_order)
                self.assertEqual(clicked_image.getpixel(_relative(clicked, click_point)), YELLOW)
                x, y = _relative(clicked, TILE)
                result = client.call("double_click", frame=clicked["frame"], x=x, y=y)
                _assert_background_telemetry(result)
                self.assertTrue(result["state"]["alternate"])

                toggled, toggled_image = _capture(client, verify_order)
                self.assertEqual(toggled_image.getpixel(_relative(toggled, TILE)), ORANGE)
                edge = (TILE[0] + 27, TILE[1])
                unzoomed_edge = toggled_image.getpixel(_relative(toggled, edge))
                self.assertNotEqual(unzoomed_edge, ORANGE)
                self.assertTrue(all(abs(channel - base) <= 18 for channel, base in zip(unzoomed_edge, CANVAS)))
                x, y = _relative(toggled, TILE)
                result = client.call("scroll", frame=toggled["frame"], x=x, y=y, delta=360)
                _assert_background_telemetry(result)
                self.assertEqual(result["state"]["zoom"], 32)

                scrolled, scrolled_image = _capture(client, verify_order)
                self.assertEqual(scrolled_image.getpixel(_relative(scrolled, edge)), ORANGE)
                position = (310, 137)
                x, y = _relative(scrolled, TILE)
                end_x, end_y = _relative(scrolled, position)
                result = client.call(
                    "drag", frame=scrolled["frame"], x=x, y=y, end_x=end_x, end_y=end_y
                )
                _assert_background_telemetry(result)
                self.assertEqual(result["state"]["tile"], list(position))

                dragged, dragged_image = _capture(client, verify_order)
                self.assertEqual(dragged_image.getpixel(_relative(dragged, position)), ORANGE)
                self.assertEqual(dragged_image.getpixel(_relative(dragged, TILE)), CANVAS)
                string = "背景 • Ω • café"
                result = client.call("type", text=string, frame=dragged["frame"])
                _assert_background_telemetry(result)
                self.assertEqual(result["state"]["text"], string)

                after, after_image = _capture(client, verify_order)
                first = _relative(after, (40, 247))
                last = _relative(after, (480, 282))
                self.assertNotEqual(
                    after_image.crop((*first, *last)).tobytes(),
                    dragged_image.crop((*first, *last)).tobytes(),
                )

                evidence = ROOT / "evidence"
                evidence.mkdir(exist_ok=True)
                before_image.save(evidence / "canvas-covered-before-031.png")
                after_image.save(evidence / "canvas-covered-after-031.png")
                x, y = _relative(after, TILE)
                self._error(client, "drag", "rejected", frame=after["frame"], x=x, y=y, end_x=end_x, end_y=end_y)
                state = client.call("inspect")["state"]
                self.assertEqual(state["revision"], 5)
                self.assertEqual(state["tile"], list(position))
                self.assertEqual(state["text"], string)
                fresh = client.call("inspect")["frame"]
                string_with_non_bmp = string + " 🖌"
                result = client.call("type", text=string_with_non_bmp, frame=fresh)
                _assert_background_telemetry(result)
                self.assertEqual(client.call("inspect")["state"]["text"], string_with_non_bmp)
        if STRICT_IDLE:
            self.assertEqual(win.foreground(), foreground)
            self.assertEqual(win.cursor(), cursor)

    def test_same_dpi_move_and_resize_rejection(self):
        with Fixture(exename="CanvasFixture.exe") as fixture, Client(fixture) as client:
            self._attach(client, fixture)
            initial = client.call("inspect")
            left, top, right, bottom = win.geometry(fixture.hwnd).outer
            width, height = right - left, bottom - top
            _move(fixture.hwnd, left + 160, top + 100, width, height)
            state = client.call("click", frame=initial["frame"], x=250, y=112)["state"]
            self.assertEqual(state["marker"], [250, 112])
            self.assertEqual(state["bounds"][:2], [left + 160, top + 100])
            current = client.call("inspect")
            _move(fixture.hwnd, left + 160, top + 100, width + 24, height)
            self._error(client, "click", "size", frame=current["frame"], x=250, y=112)
            self.assertEqual(client.call("inspect")["state"]["revision"], 1)

    def test_cross_monitor_move(self):
        monitors = _work_areas()
        if len(monitors) < 2:
            self.skipTest("One physical desktop monitor is available")
        foreground, cursor = win.foreground(), win.cursor()
        with Fixture(exename="CanvasFixture.exe") as fixture, Client(fixture) as client:
            self._attach(client, fixture)
            hwnd = fixture.hwnd
            before = win.geometry(hwnd)
            original_monitor = win.u.MonitorFromWindow(hwnd, 2)
            monitor, area = next((handle, area) for handle, area in monitors if handle != original_monitor)
            left, top, right, bottom = area
            width, height, dpi = before.shape
            origin_x = left + max(0, (right - left - width) // 2)
            origin_y = top + max(0, (bottom - top - height) // 2)
            observation, _ = _capture(client)
            _move(hwnd, origin_x, origin_y, width, height)
            self.assertEqual(win.u.MonitorFromWindow(hwnd, 2), monitor)
            moved = win.geometry(hwnd)
            self.assertNotEqual(moved.outer[:2], before.outer[:2])

            destination = (236, 115)
            x, y = _relative(observation, destination)
            if moved.shape != before.shape:
                self._error(client, "click", "size or DPI", frame=observation["frame"], x=x, y=y)
            else:
                result = client.call("click", frame=observation["frame"], x=x, y=y)
                _assert_background_telemetry(result)
                self.assertEqual(result["state"]["marker"], list(destination))

            frame, image = _capture(client)
            self.assertEqual(frame["geometry"]["dpi"], moved.dpi)
            fresh_destination = (265, 136)
            x, y = _relative(frame, fresh_destination)
            self.assertNotEqual(image.getpixel((x, y)), YELLOW)
            result = client.call("click", frame=frame["frame"], x=x, y=y)
            _assert_background_telemetry(result)
            self.assertEqual(result["state"]["marker"], list(fresh_destination))
            frame, image = _capture(client)
            self.assertEqual(image.getpixel(_relative(frame, fresh_destination)), YELLOW)
            print(f" Cross-monitor DPI {dpi} to {moved.dpi}, geometry {before.shape[:2]} to {moved.shape[:2]}.")
        if STRICT_IDLE:
            self.assertEqual(win.foreground(), foreground)
            self.assertEqual(win.cursor(), cursor)

    def test_ignored_delivery_does_not_report_success(self):
        with Fixture(exename="CanvasFixture.exe", args=["--ignore"]) as fixture, Client(fixture) as client:
            self._attach(client, fixture)
            token = client.call("inspect")["frame"]
            self._error(client, "click", "Outcome unknown", frame=token, x=250, y=100)
            adapter = af_canvas.bind(win.identity(fixture.hwnd, fixture.pid))
            self.assertEqual(adapter.snapshot()["revision"], 0)
            self._error(client, "inspect", "attach")

    def test_receiver_rejects_revoked_guard(self):
        with Fixture(exename="CanvasFixture.exe") as fixture:
            adapter = af_canvas.bind(win.identity(fixture.hwnd, fixture.pid))
            guard = win.Event("Local\\AgentFocus-Test-" + uuid.uuid4().hex)
            try:
                initial = adapter.snapshot()
                guard.signal()
                with self.assertRaisesRegex(win.Refused, "revoked"):
                    adapter.mutate("click", {"x": 250, "y": 112}, initial, guard.name)
                self.assertEqual(adapter.snapshot(), initial)
            finally:
                guard.close()

    def test_state_changes_invalidate_observation(self):
        with Fixture(exename="CanvasFixture.exe") as fixture, Client(fixture) as client:
            self._attach(client, fixture)
            first = client.call("inspect")
            adapter = af_canvas.bind(win.identity(fixture.hwnd, fixture.pid))
            adapter.mutate("click", {"x": 250, "y": 112}, first["state"], client.guard.name)
            self._error(client, "click", "state changed", frame=first["frame"], x=270, y=130)
            state = client.call("inspect")["state"]
            self.assertEqual(state["marker"], [250, 112])
            self.assertEqual(state["revision"], 1)


if __name__ == "__main__":
    unittest.main()
