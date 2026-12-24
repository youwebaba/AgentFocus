"""Offline checks for the visible evidence required by the stock ImGui trial."""

import unittest

from PIL import Image, ImageDraw

from tests.imgui_trial import verify_drag, verify_input_focus


class ImGuiPixelsTests(unittest.TestCase):
    def test_input_focus_requires_new_vertical_caret(self):
        inactive = Image.new("RGB", (32, 24), (32, 50, 77))
        active = inactive.copy()
        ImageDraw.Draw(active).line((12, 5, 12, 17), fill="white")
        tail = (8, 2, 18, 20)
        verify_input_focus(inactive, active, tail)
        with self.assertRaises(AssertionError):
            verify_input_focus(inactive, inactive, tail)
        ImageDraw.Draw(active).line((10, 16, 16, 16), fill="white")
        with self.assertRaises(AssertionError):
            verify_input_focus(inactive, active, tail)

    def test_drag_requires_translated_title_and_widgets(self):
        before = Image.new("RGB", (410, 505))
        draw = ImageDraw.Draw(before)
        draw.rectangle((90, 96, 133, 104), fill="white")
        draw.rectangle((85, 125, 105, 133), fill="blue")
        after = Image.new("RGB", before.size)
        after.paste(before.crop((60, 90, 400, 248)), (60, 340))
        verify_drag(before, after)
        with self.assertRaises(AssertionError):
            verify_drag(before, before)
        ImageDraw.Draw(after).rectangle((85, 375, 105, 383), fill="black")
        with self.assertRaises(AssertionError):
            verify_drag(before, after)


if __name__ == "__main__":
    unittest.main()
