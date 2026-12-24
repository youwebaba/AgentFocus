"""Exercise message dispatch and refusal without sending desktop input."""

import ctypes as C
from ctypes import wintypes as W
import unittest
from unittest.mock import Mock, call, patch

import af_messages as messages
from af_windows import Geometry, Identity, Refused, UnknownOutcome


class MessageInputFixture(unittest.TestCase):
    def setUp(self):
        self.target = Identity(100, 12, 20, 30, "SingleSurface", "example.exe")
        self.geo = Geometry((-300, -100, 100, 200), 144, None)
        self.client_origin = (-290, -70)
        self.client_size = (380, 260)
        self.children = []

        def set_rect(pointer, bounds):
            rect = C.cast(pointer, C.POINTER(W.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = bounds
            return True

        def client_to_screen(_, pointer):
            point = C.cast(pointer, C.POINTER(W.POINT)).contents
            point.x += self.client_origin[0]
            point.y += self.client_origin[1]
            return True

        def enum_children(_, callback, arg):
            for child in self.children:
                if not callback(child, arg):
                    break

        def contexts_equal(left, right):
            def value(context):
                return context.value if isinstance(context, C.c_void_p) else context
            return value(left) == value(right)

        active_context = messages.PER_MONITOR_V2

        def set_context(context):
            nonlocal active_context
            previous, active_context = active_context, context
            return previous

        self.windows = self.enterContext(patch.object(messages, "u"))
        self.windows.GetAncestor.return_value = self.target.hwnd
        self.windows.IsWindowVisible.return_value = True
        self.windows.IsIconic.return_value = False
        self.windows.GetWindowRect.side_effect = lambda hwnd, ptr: set_rect(ptr, self.geo.outer)
        self.windows.GetDpiForWindow.return_value = self.geo.dpi
        self.windows.GetThreadDpiAwarenessContext.side_effect = lambda: active_context
        self.windows.SetThreadDpiAwarenessContext.side_effect = set_context
        self.windows.AreDpiAwarenessContextsEqual.side_effect = contexts_equal
        self.enterContext(patch.object(messages, "window_owner", return_value=(30, 12)))
        self.enabled = self.enterContext(patch.object(messages, "_enabled", return_value=True))
        self.context = self.enterContext(patch.object(
            messages, "_window_dpi_context", return_value=messages.PER_MONITOR_V1.value
        ))
        self.enterContext(patch.object(messages, "_client_rect", side_effect=lambda hwnd, ptr:
                                        set_rect(ptr, (0, 0, *self.client_size))))
        self.enterContext(patch.object(messages, "_client_to_screen", side_effect=client_to_screen))
        self.physical = self.enterContext(patch.object(messages, "_to_physical", return_value=True))
        self.enterContext(patch.object(messages, "_enum_children", side_effect=enum_children))
        self.send = self.enterContext(patch.object(messages, "_send_message", return_value=True))
        self.sleep = self.enterContext(patch.object(messages.time, "sleep"))
        self.check = Mock()

    def dispatch(self, action, **args):
        return messages.dispatch_input(self.target, self.geo, action, args, self.check)

    def payloads(self):
        return [entry.args[1:4] for entry in self.send.call_args_list]


class MessageInputTests(MessageInputFixture):
    def test_click_maps_physical_pixels_and_bounds_send_timeout(self):
        result = self.dispatch("click", x=40, y=70)
        self.assertEqual(result, {"dispatched": True, "verified": False})
        point = 30 | (40 << 16)
        self.assertEqual(self.payloads(), [
            (messages.WM_MOUSEMOVE, 0, point),
            (messages.WM_MOUSEMOVE, 0, point),
            (messages.WM_LBUTTONDOWN, messages.MK_LBUTTON, point),
            (messages.WM_MOUSEMOVE, messages.MK_LBUTTON, point),
            (messages.WM_LBUTTONUP, 0, point),
        ])
        for entry in self.send.call_args_list:
            self.assertEqual(entry.args[0], self.target.hwnd)
            self.assertEqual(entry.args[4:6], (messages.SEND_FLAGS, messages.SEND_TIMEOUT_MS))
        self.assertEqual(self.sleep.call_args_list, [call(messages.PHASE_PAUSE)] * 3)

    def test_drag_interpolates_pressed_moves_and_releases_at_endpoint(self):
        self.dispatch("drag", x=90, y=190, end_x=10, end_y=30)
        pressed = self.payloads()[3:-2]
        expected = [(messages.WM_MOUSEMOVE, messages.MK_LBUTTON, (80 - step * 10)
                     | ((160 - step * 20) << 16)) for step in range(1, 9)]
        self.assertEqual(pressed, expected)
        self.assertEqual(self.payloads()[-1], (messages.WM_LBUTTONUP, 0, 0))
        self.assertEqual(self.sleep.call_args_list.count(call(messages.DRAG_PAUSE)), 7)

    def test_type_emits_only_characters_and_does_not_return_text(self):
        result = self.dispatch("type", text="A ~")
        self.assertEqual(self.payloads(), [(messages.WM_CHAR, ord(char), 1) for char in "A ~"])
        self.assertEqual(result, {"dispatched": True, "verified": False})

    def test_rejects_nonclient_coordinates_bad_drag_and_bad_text_before_send(self):
        for action, args in (
            ("click", {"x": 0, "y": 30}),
            ("click", {"x": True, "y": 30}),
            ("drag", {"x": 20, "y": 40, "end_x": 390, "end_y": 30}),
            ("drag", {"x": 20, "y": 40, "end_x": 20, "end_y": 40}),
            ("type", {"text": ""}),
            ("type", {"text": "a" * 129}),
            ("type", {"text": "a\rb"}),
            ("type", {"text": "é"}),
            ("type", {"text": "a", "id": "native"}),
        ):
            with self.subTest(action=action, args=args), self.assertRaises(Refused):
                self.dispatch(action, **args)
        self.send.assert_not_called()

    def test_rejects_unreliable_surface_or_geometry_before_send(self):
        self.children = [42]
        with self.assertRaisesRegex(Refused, "visible child"):
            self.dispatch("click", x=40, y=70)
        self.children = []
        self.enabled.return_value = False
        with self.assertRaisesRegex(Refused, "enabled"):
            self.dispatch("click", x=40, y=70)
        self.enabled.return_value = True
        self.context.return_value = None
        with self.assertRaisesRegex(Refused, "DPI awareness"):
            self.dispatch("click", x=40, y=70)
        self.context.return_value = messages.PER_MONITOR_V1.value
        self.windows.GetDpiForWindow.return_value = 96
        with self.assertRaisesRegex(Refused, "bounds or DPI"):
            self.dispatch("click", x=40, y=70)
        self.windows.GetDpiForWindow.return_value = 144
        self.client_origin = (-299, -101)
        with self.assertRaisesRegex(Refused, "Client bounds"):
            self.dispatch("click", x=40, y=70)
        self.send.assert_not_called()

    def test_pre_dispatch_consent_refusal_sends_nothing(self):
        self.check.side_effect = Refused("Revoked")
        with self.assertRaisesRegex(Refused, "Revoked"):
            self.dispatch("click", x=40, y=70)
        self.send.assert_not_called()

    def test_legacy_dpi_requires_proven_one_to_one_physical_mapping(self):
        self.context.return_value = messages.LEGACY_CONTEXTS[0].value
        self.dispatch("click", x=40, y=70)
        self.assertTrue(self.physical.called)
        self.send.reset_mock()

        def simulate_scaled_window(_, pointer):
            point = C.cast(pointer, C.POINTER(W.POINT)).contents
            point.x -= 10
            return True

        self.physical.side_effect = simulate_scaled_window
        with self.assertRaisesRegex(Refused, "virtualized"):
            self.dispatch("click", x=40, y=70)
        self.send.assert_not_called()

    def test_partial_drag_revocation_stops_before_next_message(self):
        def require_consent():
            if self.send.call_count == 4:
                raise Refused("Revoked")

        self.check.side_effect = require_consent
        with self.assertRaisesRegex(UnknownOutcome, "dispatch began.*mouse button down.*inspect"):
            self.dispatch("drag", x=40, y=70, end_x=100, end_y=120)
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(self.payloads()[-1][:2], (messages.WM_MOUSEMOVE, messages.MK_LBUTTON))

    def test_client_offset_change_after_first_message_stops_sequence(self):
        def move_client(_):
            self.client_origin = (-291, -70)

        self.sleep.side_effect = move_client
        with self.assertRaises(UnknownOutcome):
            self.dispatch("click", x=40, y=70)
        self.send.assert_called_once()

    def test_first_message_timeout_is_unknown_and_sends_no_followups(self):
        self.send.return_value = False
        with self.assertRaisesRegex(UnknownOutcome, "^Window input message failed or timed out$"):
            self.dispatch("click", x=40, y=70)
        self.send.assert_called_once()
        self.sleep.assert_not_called()

    def test_button_transition_timeout_warns_of_possible_held_button(self):
        for timeout_at in (3, 5):
            with self.subTest(timeout_at=timeout_at):
                self.send.reset_mock()
                self.send.side_effect = [True] * (timeout_at - 1) + [False]
                with self.assertRaisesRegex(UnknownOutcome, "timed out.*mouse button down.*inspect"):
                    self.dispatch("click", x=40, y=70)
                self.assertEqual(self.send.call_count, timeout_at)

    def test_revocation_after_confirmed_release_omits_held_button_warning(self):
        def require_consent():
            if self.send.call_count == 5:
                raise Refused("Revoked")

        self.check.side_effect = require_consent
        with self.assertRaisesRegex(UnknownOutcome, "^Message input was interrupted after dispatch began$"):
            self.dispatch("click", x=40, y=70)
        self.assertEqual(self.send.call_count, 5)
        self.assertEqual(self.payloads()[-1][0], messages.WM_LBUTTONUP)


class PointerPacketTests(MessageInputFixture):
    def setUp(self):
        super().setUp()
        self.pointer = (0, 400)

        def physical_cursor(pointer):
            position = C.cast(pointer, C.POINTER(W.POINT)).contents
            position.x, position.y = self.pointer
            return True

        self.enterContext(patch.object(messages, "_physical_cursor", side_effect=physical_cursor))
        self.window_at_point = self.enterContext(patch.object(
            messages, "_window_at_physical_point", return_value=300
        ))
        self.windows.GetForegroundWindow.return_value = 300
        self.post = self.enterContext(patch.object(messages, "_post_message", return_value=True))
        self.packet_guard = Mock()

    def packet(self, action, *, imgui_drag=False, **args):
        return messages.dispatch_input(self.target, self.geo, action, args, self.check,
                                       packet_guard=self.packet_guard, imgui_drag=imgui_drag)

    def test_imgui_drag_posts_opposite_wheel_deltas_at_signed_screen_endpoint(self):
        self.packet("drag", imgui_drag=True, x=40, y=70, end_x=100, end_y=80)
        start, end = 30 | (40 << 16), 90 | (50 << 16)
        screen_end = (-200 & 0xFFFF) | ((-20 & 0xFFFF) << 16)
        self.assertEqual(self.post.call_args_list, [
            call(self.target.hwnd, messages.WM_MOUSEMOVE, 0, start),
            call(self.target.hwnd, messages.WM_LBUTTONDOWN, 1, start),
            call(self.target.hwnd, messages.WM_MOUSEMOVE, 1, end),
            call(self.target.hwnd, messages.WM_MOUSEWHEEL, 0x00010001, screen_end),
            call(self.target.hwnd, messages.WM_MOUSEWHEEL, 0xFFFF0001, screen_end),
            call(self.target.hwnd, messages.WM_LBUTTONUP, 0, end),
        ])

    def test_imgui_drag_refuses_bad_action_guard_endpoint_or_hung_target(self):
        args = {"x": 40, "y": 70, "end_x": 100, "end_y": 80}
        with self.assertRaisesRegex(Refused, "guarded drag"):
            self.packet("click", imgui_drag=True, x=40, y=70)
        with self.assertRaisesRegex(Refused, "guarded drag"):
            messages.dispatch_input(self.target, self.geo, "drag", args, self.check, imgui_drag=True)
        self.send.return_value = False
        with self.assertRaisesRegex(Refused, "readiness"):
            self.packet("drag", imgui_drag=True, **args)
        self.send.reset_mock()
        self.geo = Geometry((32700, -100, 33100, 200), 144, None)
        self.client_origin = (32710, -70)
        with self.assertRaisesRegex(Refused, "signed screen"):
            self.packet("drag", imgui_drag=True, **args)
        self.send.assert_not_called()
        self.post.assert_not_called()

    def test_imgui_drag_revocation_between_wheel_events_stops_packet(self):
        self.packet_guard.side_effect = [None] * 4 + [Refused("Revoked")]
        with self.assertRaisesRegex(UnknownOutcome, "mouse button down.*inspect"):
            self.packet("drag", imgui_drag=True, x=40, y=70, end_x=100, end_y=80)
        self.assertEqual(self.post.call_count, 4)
        self.assertEqual(self.post.call_args.args[1:3], (messages.WM_MOUSEWHEEL, 0x00010001))

    def test_packet_click_and_drag_post_exact_order(self):
        start, end = 30 | (40 << 16), 90 | (100 << 16)
        for action, args, events in (
            ("click", {"x": 40, "y": 70}, [(messages.WM_LBUTTONUP, 0, start)]),
            ("drag", {"x": 40, "y": 70, "end_x": 100, "end_y": 130}, [
                (messages.WM_MOUSEMOVE, messages.MK_LBUTTON, end),
                (messages.WM_LBUTTONUP, 0, end),
            ]),
        ):
            with self.subTest(action=action):
                self.post.reset_mock()
                self.send.reset_mock()
                self.sleep.reset_mock()
                result = self.packet(action, **args)
                self.assertEqual(result, {"dispatched": True, "verified": False, "queued": True})
                self.assertEqual(self.payloads(), [(messages.WM_NULL, 0, 0)])
                expected = [(messages.WM_MOUSEMOVE, 0, start),
                            (messages.WM_LBUTTONDOWN, messages.MK_LBUTTON, start), *events]
                self.assertEqual(self.post.call_args_list,
                                 [call(self.target.hwnd, *event) for event in expected])
                self.sleep.assert_called_once_with(messages.PHASE_PAUSE)

    def test_packet_type_remains_synchronous(self):
        self.assertEqual(self.packet("type", text="a"), {"dispatched": True, "verified": False})
        self.assertEqual(self.payloads(), [(messages.WM_CHAR, 97, 1)])
        self.post.assert_not_called()

    def test_hung_preflight_refuses_without_posting(self):
        self.send.return_value = False
        with self.assertRaisesRegex(Refused, "readiness"):
            self.packet("click", x=40, y=70)
        self.assertEqual(self.payloads(), [(messages.WM_NULL, 0, 0)])
        self.post.assert_not_called()

    def test_exposed_client_refuses_but_covered_client_does_not(self):
        self.pointer = (-275, -55)
        self.window_at_point.return_value = self.target.hwnd
        with self.assertRaisesRegex(Refused, "exposed client"):
            self.packet("click", x=40, y=70)
        self.post.assert_not_called()
        self.window_at_point.return_value = 300
        self.packet("click", x=40, y=70)
        self.assertEqual(self.post.call_count, 3)

    def test_revocation_after_down_stops_all_further_posts(self):
        self.packet_guard.side_effect = [None, None, Refused("Revoked")]
        with self.assertRaisesRegex(UnknownOutcome, "mouse button down.*inspect"):
            self.packet("drag", x=40, y=70, end_x=100, end_y=130)
        self.assertEqual(self.post.call_count, 2)
        self.sleep.assert_not_called()

    def test_release_post_failure_is_unknown(self):
        self.post.side_effect = [True, True, False]
        with self.assertRaisesRegex(UnknownOutcome, "mouse button down.*inspect"):
            self.packet("click", x=40, y=70)
        self.assertEqual(self.post.call_count, 3)
        self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
