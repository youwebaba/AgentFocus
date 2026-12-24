"""Visual-control broker checks without launching or controlling a window."""

import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from af_broker import Attachment, Broker
from af_windows import Geometry, Identity, Refused, UnknownOutcome
from agentfocus import DEFINITIONS


class VisualScopeTests(unittest.TestCase):
    def setUp(self):
        self.geo = Geometry((10, 20, 114, 124), 96, (12, 22, 112, 122))
        target = Identity(123, 456, 789, 12, "Example", "Example.exe")
        attachment = Attachment(target, "visual_control", Mock(), Mock(), ready=True)
        attachment.until = time.monotonic() + 300
        self.broker = object.__new__(Broker)
        self.broker.authorization = None
        self.broker.attachment = attachment
        self.broker.frame = None
        self.broker.lock = threading.RLock()
        self.broker.operation = None
        self.broker.stopped = threading.Event()
        self.broker._check = Mock(return_value=True)
        self.broker._state = Mock(return_value=({}, {"controls": [], "sensitive": False, "truncated": False}))
        self.geometry = self.enterContext(patch("af_broker.geometry", return_value=self.geo))
        self.dispatch = self.enterContext(patch("af_messages.dispatch_input", return_value={}))
        self.rgb = Image.new("RGB", (100, 100))
        self.rgb.putpixel((99, 99), (50, 50, 50))
        self.broker._wgc = Mock(side_effect=lambda *args, **kwargs: ("image", (100, 100), (2, 2), self.rgb.tobytes()))

    def shot(self):
        return self.broker.observe("wgc")["frame"]

    def test_scope_advertises_only_supported_actions(self):
        self.assertIn("visual_control", DEFINITIONS["attach"]["properties"]["scope"]["enum"])
        status = self.broker.status()
        self.assertEqual(status["backend"], "window_messages")
        self.assertEqual(status["mutation_actions"], ["click", "drag", "type"])
        self.assertEqual(status["pointer_delivery"], "synchronous")
        self.assertEqual(DEFINITIONS["attach"]["properties"]["pointer_delivery"]["enum"],
                         ["synchronous", "queued", "imgui_win32"])

    def test_queued_pointer_delivery_requires_visual_scope(self):
        for scope in ("inspect", "capture", "control"):
            for mode in ("queued", "imgui_win32"):
                with self.subTest(scope=scope, mode=mode), self.assertRaisesRegex(Refused, "requires the visual_control scope"):
                    self.broker.attach(123, 456, scope, pointer_delivery=mode)

    def test_imgui_mode_adds_wheel_only_to_drag(self):
        self.broker.attachment.pointer_delivery = "imgui_win32"
        self.broker.mutate("click", self.shot(), x=30, y=40)
        self.assertIn("packet_guard", self.dispatch.call_args.kwargs)
        self.assertNotIn("imgui_drag", self.dispatch.call_args.kwargs)
        self.broker.mutate("type", self.shot(), text="one")
        self.assertEqual(self.dispatch.call_args.kwargs, {})
        self.broker.mutate("drag", self.shot(), x=30, y=40, end_x=60, end_y=40)
        self.assertIn("packet_guard", self.dispatch.call_args.kwargs)
        self.assertIs(self.dispatch.call_args.kwargs["imgui_drag"], True)

    def test_queued_attachment_uses_distinct_consent(self):
        target = self.broker.attachment.target
        self.broker.attachment = None
        self.broker.consent_factory = Mock(return_value=Mock(decision="ALLOW"))
        with (patch("af_broker.identity", return_value=target), patch("af_broker.foreground", return_value=(1, 2)),
              patch("af_broker.Event"), patch("af_broker.ForegroundWatch")):
            status = self.broker.attach(target.hwnd, target.pid, "visual_control", pointer_delivery="queued")
        attached = self.broker.attachment
        self.broker.consent_factory.assert_called_once_with(target, "visual_queued", attached.guard)
        self.assertEqual(status["scope"], "visual_control")
        self.assertEqual(status["pointer_delivery"], "queued")

    def test_only_queued_pointer_operations_get_a_packet_guard(self):
        attachment = self.broker.attachment
        attachment.pointer_delivery = "queued"
        attachment.guard.revoked.return_value = False
        self.broker.mutate("click", self.shot(), x=30, y=40)
        packet_guard = self.dispatch.call_args.kwargs["packet_guard"]
        packet_guard()
        self.broker.mutate("type", self.shot(), text="one")
        self.assertNotIn("packet_guard", self.dispatch.call_args.kwargs)
        self.broker.mutate("drag", self.shot(), x=30, y=40, end_x=60, end_y=40)
        self.assertIn("packet_guard", self.dispatch.call_args.kwargs)
        attachment.pointer_delivery = "synchronous"
        self.broker.mutate("click", self.shot(), x=30, y=40)
        self.assertNotIn("packet_guard", self.dispatch.call_args.kwargs)

    def test_packet_guard_refuses_revocation_activation_and_expiry(self):
        attachment = self.broker.attachment
        attachment.pointer_delivery = "queued"
        attachment.guard.revoked.return_value = False
        attachment.watch = Mock(activated=threading.Event())
        self.broker.mutate("click", self.shot(), x=30, y=40)
        packet_guard = self.dispatch.call_args.kwargs["packet_guard"]
        packet_guard()

        attachment.watch.activated.set()
        with self.assertRaisesRegex(Refused, "revoked"):
            packet_guard()
        attachment.watch.activated.clear()

        attachment.guard.revoked.return_value = True
        with self.assertRaisesRegex(Refused, "revoked"):
            packet_guard()
        attachment.guard.revoked.return_value = False

        with patch("af_broker.time.monotonic", return_value=time.monotonic() + 31):
            with self.assertRaisesRegex(Refused, "expired"):
                packet_guard()

        self.broker.attachment = None
        with self.assertRaisesRegex(Refused, "revoked"):
            packet_guard()

    def test_click_allows_small_unrelated_change_and_consumes_token(self):
        token = self.shot()
        self.rgb.putpixel((90, 90), (255, 0, 0))
        result = self.broker.mutate("click", token, x=30, y=40)
        self.assertTrue(result["dispatched"])
        self.assertFalse(result["verified"])
        self.assertEqual(self.dispatch.call_args.args[2:4], ("click", {"x": 32, "y": 42}))
        with self.assertRaisesRegex(Refused, "consumed"):
            self.broker.mutate("click", token, x=30, y=40)
        self.assertEqual(self.dispatch.call_count, 1)

    def test_drag_rejects_changed_pixels_at_destination(self):
        token = self.shot()
        self.rgb.putpixel((71, 70), (0, 255, 0))
        with self.assertRaisesRegex(Refused, "input location"):
            self.broker.mutate("drag", token, x=30, y=40, end_x=70, end_y=70)
        self.dispatch.assert_not_called()

    def test_drag_rejects_changed_pixels_along_its_path(self):
        token = self.shot()
        self.rgb.putpixel((50, 50), (255, 0, 0))
        with self.assertRaisesRegex(Refused, "input location"):
            self.broker.mutate("drag", token, x=20, y=25, end_x=80, end_y=75)
        self.dispatch.assert_not_called()

    def test_drag_allows_small_change_off_its_path(self):
        token = self.shot()
        self.rgb.putpixel((80, 25), (255, 0, 0))
        self.broker.mutate("drag", token, x=20, y=25, end_x=80, end_y=75)
        self.dispatch.assert_called_once()

    def test_later_screenshot_cannot_authorize_type(self):
        self.broker.mutate("click", self.shot(), x=30, y=40)
        self.shot()
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")
        self.dispatch.assert_called_once()

    def test_inspect_invalidates_click_before_first_screenshot(self):
        self.broker.mutate("click", self.shot(), x=30, y=40)
        self.broker.observe()
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")
        self.dispatch.assert_called_once()

    def test_failed_capture_invalidates_click(self):
        self.broker.mutate("click", self.shot(), x=30, y=40)
        with patch.object(self.broker, "_wgc", side_effect=Refused("Capture failed")):
            with self.assertRaisesRegex(Refused, "Capture failed"):
                self.shot()
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")
        self.dispatch.assert_called_once()

    def test_other_mutation_invalidates_even_when_refused(self):
        self.broker.mutate("click", self.shot(), x=30, y=40)
        with self.assertRaisesRegex(Refused, "outside the observed frame"):
            self.broker.mutate("drag", self.shot(), x=30, y=40, end_x=100, end_y=100)
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")
        self.dispatch.assert_called_once()

    def test_refuses_large_change_away_from_input(self):
        token = self.shot()
        self.rgb.paste((255, 0, 0), (70, 70, 90, 90))
        with self.assertRaisesRegex(Refused, "Too many"):
            self.broker.mutate("click", token, x=30, y=40)
        self.dispatch.assert_not_called()

    def test_refuses_geometry_drift_with_same_dimensions(self):
        token = self.shot()
        self.geometry.return_value = Geometry((11, 20, 115, 124), 96, (13, 22, 113, 122))
        with self.assertRaisesRegex(Refused, "geometry changed"):
            self.broker.mutate("click", token, x=30, y=40)
        self.dispatch.assert_not_called()

    def test_refuses_inspect_token_printwindow_and_unsupported_operation(self):
        with self.assertRaisesRegex(Refused, "fresh WGC"):
            self.broker.mutate("click", self.broker.observe()["frame"], x=30, y=40)
        with self.assertRaisesRegex(Refused, "Graphics Capture"):
            self.broker.observe("printwindow")
        with self.assertRaisesRegex(Refused, "only supports"):
            self.broker.mutate("double_click", self.shot(), x=30, y=40)
        self.dispatch.assert_not_called()

    def test_capture_preserves_sensitive_and_truncation_vetoes(self):
        for key in ("sensitive", "truncated"):
            self.broker._state.return_value[1][key] = True
            with self.assertRaises(Refused):
                self.shot()
            self.broker._state.return_value[1][key] = False
        self.broker._wgc.assert_not_called()

    def test_type_requires_new_frame_and_click_and_allows_small_caret_change(self):
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")
        token = self.shot()
        self.broker.mutate("click", token, x=30, y=40)
        with self.assertRaisesRegex(Refused, "consumed"):
            self.broker.mutate("type", token, text="one")
        self.broker.mutate("click", self.shot(), x=30, y=40)
        token = self.shot()
        self.rgb.paste((255, 255, 255), (30, 34, 31, 50))
        self.broker.mutate("type", token, text="one")
        self.assertEqual(self.dispatch.call_args.args[2:4], ("type", {"text": "one"}))
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="two")

    def test_type_refuses_invalid_text_and_drag_clears_click(self):
        for args in ({"text": ""}, {"text": "a" * 129}, {"text": "a\n"}, {"text": "é"},
                     {"text": "one", "id": "textbox"}):
            self.broker.mutate("click", self.shot(), x=30, y=40)
            with self.assertRaisesRegex(Refused, "printable ASCII"):
                self.broker.mutate("type", self.shot(), **args)
        self.broker.mutate("click", self.shot(), x=30, y=40)
        self.broker.mutate("drag", self.shot(), x=30, y=40, end_x=70, end_y=70)
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")

    def test_type_refuses_expired_click_even_with_new_frame(self):
        self.broker.mutate("click", self.shot(), x=30, y=40)
        attachment = self.broker.attachment
        point, geo, deadline = attachment.visual_click
        self.assertLessEqual(deadline - time.monotonic(), 30)
        attachment.visual_click = (point, geo, time.monotonic() - 1)
        with self.assertRaisesRegex(Refused, "preceding visual click"):
            self.broker.mutate("type", self.shot(), text="one")
        self.assertIsNone(attachment.visual_click)

    def test_click_deadline_also_applies_after_screenshot(self):
        self.broker.mutate("click", self.shot(), x=30, y=40)
        token = self.shot()
        _, deadline = self.broker.frame.visual_click
        self.assertLessEqual(deadline, self.broker.frame.expires)
        with patch("af_broker.time.monotonic", return_value=deadline + 0.001):
            # Keep the screenshot valid to isolate the preceding click deadline.
            self.broker.frame.expires = deadline + 1
            with self.assertRaisesRegex(Refused, "preceding visual click"):
                self.broker.mutate("type", token, text="one")
        self.dispatch.assert_called_once()

    def test_uncertain_dispatch_revokes_attachment(self):
        self.dispatch.side_effect = UnknownOutcome("Interrupted after send")
        guard = self.broker.attachment.guard
        with self.assertRaisesRegex(UnknownOutcome, "revoked"):
            self.broker.mutate("click", self.shot(), x=30, y=40)
        self.assertIsNone(self.broker.attachment)
        guard.signal.assert_called_once()
