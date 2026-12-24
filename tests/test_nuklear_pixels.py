"""Offline checks for the Nuklear trial's pixel evidence and completion gates."""

import unittest

from PIL import Image, ImageDraw

from tests.nuklear_trial import finish_report, verify_widgets_text


class NuklearPixelTests(unittest.TestCase):
    def frame(self, offset=0):
        frame = Image.new("RGB", (802, 632), (38, 38, 38))
        draw = ImageDraw.Draw(frame)
        for x, y in ((38 + offset, 135), (166 + offset, 337)):
            for column in range(7):
                start = x + column * 7
                draw.line((start, y, start, y + column + 4), fill="white")
                draw.line((start, y + 4, start + 4, y + 4), fill="white")
        return frame

    def test_accepts_matching_glyphs_at_original_and_dragged_positions(self):
        verify_widgets_text(self.frame())
        verify_widgets_text(self.frame(offset=175), offset=175)

    def test_rejects_unchanged_position_missing_glyph_and_extra_mark(self):
        intact = self.frame()
        missing = intact.copy()
        ImageDraw.Draw(missing).rectangle((208, 335, 214, 350), fill=(38, 38, 38))
        extra = intact.copy()
        extra.putpixel((240, 342), (255, 255, 255))
        for frame, offset in ((intact, 175), (missing, 0), (extra, 0)):
            with self.subTest(offset=offset), self.assertRaises(AssertionError):
                verify_widgets_text(frame, offset=offset)


class NuklearAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.report = dict(attended=True, detached=True, target_activation_observed=False,
                           target_foreground_observed=False, stacking_violation_observed=False,
                           stable_stacking_checks=23, unrelated_pid_switches=2, cursor_motion_observed=True)

    def test_attended_switches_with_cursor_motion_complete(self):
        finish_report(self.report)
        self.assertTrue(self.report["completed"])
        self.assertTrue(self.report["active_use_verified"])
        self.assertEqual(self.report["outcome"], "passed")

    def test_attended_idle_is_inconclusive(self):
        for field, value in (("unrelated_pid_switches", 1), ("cursor_motion_observed", False)):
            with self.subTest(field=field):
                report = {**self.report, field: value}
                finish_report(report)
                self.assertFalse(report["completed"])
                self.assertFalse(report["active_use_verified"])
                self.assertEqual(report["outcome"], "inconclusive")
                self.assertNotIn("failure", report)

    def test_activation_stacking_and_detach_failures_cannot_complete(self):
        for field, value in (("target_activation_observed", True), ("target_foreground_observed", True),
                             ("stacking_violation_observed", True), ("stable_stacking_checks", 0),
                             ("detached", False)):
            with self.subTest(field=field):
                report = {**self.report, field: value}
                finish_report(report)
                self.assertFalse(report["completed"])
                self.assertEqual(report["outcome"], "failed")
                self.assertIn("failure", report)
