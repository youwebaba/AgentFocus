"""MCP integration against the isolated non-activating WinForms fixture."""

import base64
import ctypes as C
from ctypes import wintypes as W
import io
import os
import unittest
from unittest.mock import patch

from PIL import Image

from af_windows import api, foreground, window_owner
from tests.support import Client, Fixture, assert_background_stacking


send_text = api(C.WinDLL("user32", use_last_error=True), "SendMessageTimeoutW",
                W.LPARAM, W.HWND, W.UINT, W.WPARAM,
                W.LPCWSTR, W.UINT, W.UINT, C.POINTER(C.c_size_t))


def named(observation, name):
    return next(control for control in observation["state"]["controls"] if control["name"] == name)


def point(control):
    bounds = control["bounds"]
    return {axis: int(bounds[axis] + bounds[extent] / 2) for axis, extent in (("x", "width"), ("y", "height"))}


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(Fixture())
        self.client = self.enterContext(Client(self.fixture))
        self.original = foreground()
        self.client.attach()
        assert_background_stacking(self.fixture.hwnd, self.original)

    def assert_refuses(self, name, **args):
        result = self.client.tool(name, **args)
        self.assertTrue(result.get("isError"), result)
        return result

    def assert_telemetry(self, result):
        telemetry = result["telemetry"]
        self.assertFalse(telemetry["target_foreground_observed"])
        self.assertFalse(telemetry["guard_revoked"])
        if os.environ.get("AGENTFOCUS_TEST_STRICT_IDLE") == "1":
            self.assertEqual(telemetry["foreground_before"], self.original[0])
            self.assertEqual(telemetry["foreground_after"], self.original[0])
            self.assertTrue(telemetry["focus_unchanged"])
            self.assertFalse(telemetry["cursor_motion_observed"])
        self.assertGreaterEqual(telemetry["cursor_samples"], 2)
        if not telemetry["cursor_motion_observed"]:
            self.assertEqual(telemetry["cursor_before"], telemetry["cursor_after"])

    def test_discovery_relative_click_resize_and_replay(self):
        results = self.client.call("discover", pid=self.fixture.pid, executable="FIXTURE.EXE")["windows"]
        self.assertEqual(results, [{"hwnd": self.fixture.hwnd, "pid": self.fixture.pid, "executable": "Fixture.exe"}])
        observation = self.client.call("inspect")
        edit = named(observation, "Fixture input")
        self.assert_refuses("type", frame=observation["frame"], id="bogus", text="refused")
        self.assert_refuses("type", frame=observation["frame"], id=edit["id"], text="consumed")
        observation = self.client.call("inspect")
        result = self.client.call("type", frame=observation["frame"], id=edit["id"], text="MCP Verified")
        self.assertEqual(result["value"], "MCP Verified")
        self.assertTrue(result["verified"])
        assert_background_stacking(self.fixture.hwnd, self.original)
        self.assert_telemetry(result)

        observation = self.client.call("inspect")
        position = point(named(observation, "Apply fixture"))
        self.fixture.move(160, 100)
        assert_background_stacking(self.fixture.hwnd, self.original)
        result = self.client.call("click", frame=observation["frame"], **position)
        self.assertTrue(result["invoked"])
        self.assert_telemetry(result)
        self.assert_refuses("click", frame=observation["frame"], **position)
        observation = self.client.call("inspect")
        named(observation, "Applied: MCP Verified")
        assert_background_stacking(self.fixture.hwnd, self.original)
        self.fixture.resize(21, 3)
        rejected = self.assert_refuses("click", frame=observation["frame"], **position)
        self.assertIn("size or DPI", rejected["content"][0]["text"])
        observation = self.client.call("inspect")
        self.assert_refuses("click", frame=observation["frame"], x=0, y=0)
        self.assertNotEqual(foreground()[1], self.fixture.pid)
        if os.environ.get("AGENTFOCUS_TEST_STRICT_IDLE") == "1":
            self.assertEqual(foreground(), self.original)

    def test_same_size_native_state_drift(self):
        observation = self.client.call("inspect")
        edit = named(observation, "Fixture input")
        child = int(edit["id"].split(".")[-1])
        self.assertEqual(window_owner(child)[1], self.fixture.pid)
        reply = C.c_size_t()
        # Simulate an out-of-band change to this fixture's native child.
        self.assertTrue(send_text(
            child, 0x000C, 0, "Changed outside MCP", 2, 500, C.byref(reply),
        ))
        self.assertTrue(reply.value)
        button = point(named(observation, "Apply fixture"))
        denied = self.assert_refuses("click", frame=observation["frame"], **button)
        self.assertIn("state changed", denied["content"][0]["text"])
        current = self.client.call("inspect")
        self.assertEqual(named(current, "Fixture input")["value"], "Changed outside MCP")
        named(current, "Not applied")

    def assert_image(self, backend):
        result = self.client.tool("screenshot", backend=backend)
        self.assertFalse(result.get("isError"), result)
        item = result["content"][0]
        self.assertEqual(item["mimeType"], "image/png")
        details = result["structuredContent"]
        self.assert_telemetry(details)
        geo = details["geometry"]
        with Image.open(io.BytesIO(base64.b64decode(item["data"]))) as image:
            self.assertEqual(image.size, (geo["width"], geo["height"]))
            self.assertTrue(any(lo != hi for lo, hi in image.convert("RGB").getextrema()))
        return details

    def test_printwindow(self):
        details = self.assert_image("printwindow")
        self.assertEqual(details["geometry"]["origin"], "outer_window")

    def test_changed_pixels_refuse_coordinate_dispatch(self):
        observation = self.client.call("inspect")
        position = point(named(observation, "Apply fixture"))
        details = self.assert_image("printwindow")
        broker = self.client.broker
        original = broker._printwindow

        def changed_pixels(attached, geo):
            value, size, offset, _ = original(attached, geo)
            return value, size, offset, b"\0" * 32

        with patch.object(broker, "_printwindow", side_effect=changed_pixels):
            result = self.assert_refuses("click", frame=details["frame"], **position)
        self.assertIn("Captured pixels changed", result["content"][0]["text"])
        named(self.client.call("inspect"), "Not applied")

    def test_late_revocation_reports_unknown_without_retry(self):
        observation = self.client.call("inspect")
        position = point(named(observation, "Apply fixture"))
        broker = self.client.broker
        original = broker._native

        def revoke_after_delivery(attached, shape, action, mutation=False, **args):
            result = original(attached, shape, action, mutation, **args)
            if mutation:
                self.client.revoke()
            return result

        with patch.object(broker, "_native", side_effect=revoke_after_delivery):
            result = self.assert_refuses("click", frame=observation["frame"], **position)
        self.assertIn("Outcome unknown", result["content"][0]["text"])
        self.assertFalse(self.client.call("status")["attached"])
        self.assert_refuses("click", frame=observation["frame"], **position)
        self.client.attach()
        named(self.client.call("inspect"), "Applied: original")

    @unittest.skipUnless(os.environ.get("AGENTFOCUS_TEST_WGC") == "1", "Requires WGC desktop capture access")
    def test_wgc_coordinates(self):
        observation = self.client.call("inspect")
        details = self.assert_image("wgc")
        self.assertEqual(details["geometry"]["origin"], "dwm_extended_frame")
        position = point(named(observation, "Apply fixture"))
        position["x"] -= details["geometry"]["outer_offset_x"]
        position["y"] -= details["geometry"]["outer_offset_y"]
        self.fixture.move(99, 61)
        result = self.client.call("click", frame=details["frame"], **position)
        self.assertTrue(result["invoked"])
        named(self.client.call("inspect"), "Applied: original")


if __name__ == "__main__":
    unittest.main()
