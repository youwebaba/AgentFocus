"""Exercise stock Dear ImGui as a disposable background target through MCP."""

import argparse
import base64
import ctypes as C
from ctypes import wintypes as W
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from PIL import Image, ImageChops

from af_windows import (BROKER_ROOT, ENUM, ForegroundWatch, Refused, api, cursor, foreground, geometry,
                        identity, process, u, window_owner)
from tests.attended import ProductionClient
from tests.support import Client, assert_background_stacking

enum_children = api(u, "EnumChildWindows", W.BOOL, W.HWND, ENUM, W.LPARAM)
client_to_screen = api(u, "ClientToScreen", W.BOOL, W.HWND, C.POINTER(W.POINT))


def owned_windows(pid, *, hidden_sample=False):
    handles = []

    @ENUM
    def collect(hwnd, _):
        try:
            if window_owner(hwnd)[1] != pid:
                return True
            name = C.create_unicode_buffer(256)
            if hidden_sample:
                if u.GetClassNameW(hwnd, name, len(name)) and name.value == "ImGui Example":
                    handles.append(hwnd)
            elif u.IsWindowVisible(hwnd):
                handles.append(hwnd)
        except Refused:
            pass
        return True

    u.EnumWindows(collect, 0)
    return handles


def child_windows(hwnd):
    handles = []

    @ENUM
    def collect(child, _):
        handles.append(child)
        return True

    enum_children(hwnd, collect, 0)
    return handles


def client_top(hwnd):
    origin = W.POINT()
    assert client_to_screen(hwnd, C.byref(origin))
    return origin.y - geometry(hwnd).outer[1]


class Activation:
    def signal(self):
        pass


class ImGuiTarget:
    def __init__(self, directory):
        self.directory = directory
        self.exe = (BROKER_ROOT / "build/imgui/example_win32_directx11.exe").resolve(strict=True)

    def __enter__(self):
        startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
        self.launched = time.time_ns() // 100 + 116444736000000000
        self.proc = subprocess.Popen([str(self.exe)], cwd=self.directory, startupinfo=startup,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        self.pid = self.proc.pid
        self.watch = None
        try:
            self.watch = ForegroundWatch(self.pid, Activation())
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and self.proc.poll() is None:
                assert foreground()[1] != self.pid, "Stock sample became foreground"
                candidates = owned_windows(self.pid, hidden_sample=True)
                if candidates:
                    assert len(candidates) == 1, "Sample produced multiple top-level windows"
                    self.hwnd = candidates[0]
                    name = C.create_unicode_buffer(256)
                    created, exe = process(self.pid)
                    assert (u.GetClassNameW(self.hwnd, name, len(name)) and name.value == "ImGui Example"
                            and Path(exe) == self.exe and created >= self.launched - 300_000
                            and not u.IsWindowVisible(self.hwnd)), "Unexpected hidden sample identity"
                    if not u.SetWindowPos(self.hwnd, 1, 0, 0, 0, 0, 0x0053):
                        raise RuntimeError("Could not reveal the sample at the bottom without activating it")
                    self.target = identity(self.hwnd, self.pid)
                    self.verify()
                    assert_background_stacking(self.hwnd, foreground())
                    return self
                time.sleep(0.01)
            raise RuntimeError("Stock sample did not create an eligible background window")
        except BaseException:
            self.__exit__()
            raise

    def verify(self):
        if (self.proc.poll() is not None or foreground()[1] == self.pid or self.watch.activated.is_set()
                or self.target != identity(self.hwnd, self.pid)
                or self.target.window_class != "ImGui Example"
                or Path(self.target.exe) != self.exe or self.target.created < self.launched - 300_000
                or owned_windows(self.pid) != [self.hwnd]):
            raise Refused("Fresh stock ImGui test window identity or background state changed")

    def __exit__(self, *_):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=5)
        finally:
            if self.watch:
                self.watch.close()


class ImGuiClient(Client):
    def _consent(self, target, scope, guard):
        self.fixture.verify()
        return super()._consent(target, scope, guard)

    def attach(self, scope="control", **options):
        return self.call("attach", hwnd=self.fixture.hwnd, pid=self.fixture.pid, scope=scope, **options)


class AttendedImGuiClient(ProductionClient):
    def __init__(self, target):
        self.fixture = target
        super().__init__(time.monotonic() + 120, target.verify)

    def __enter__(self):
        super().__enter__()
        try:
            reply = self.request("initialize", {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "attended-visual-test", "version": "1"},
                "capabilities": {},
            })
            if (reply.get("serverInfo", {}).get("name") != "AgentFocus"
                    or reply.get("protocolVersion") != "2025-11-25"):
                raise RuntimeError("Unexpected AgentFocus MCP initialization response")
            self.send("notifications/initialized", {})
            return self
        except BaseException:
            self.__exit__()
            raise

    def tool(self, name, **args):
        timeout = 65 if name == "attach" else 8
        return self.request("tools/call", {"name": name, "arguments": args}, timeout)

    def call(self, name, **args):
        result = self.tool(name, **args)
        require_success(result)
        return result["structuredContent"]

    def attach(self, scope, **options):
        return self.call("attach", hwnd=self.fixture.hwnd, pid=self.fixture.pid, scope=scope, **options)


class DesktopMonitor:
    def __init__(self, target, report):
        self.target = target
        self.report = report
        self.stop = threading.Event()

    def __enter__(self):
        self.started = time.monotonic()
        self.report.update(unrelated_pid_switches=0, cursor_motion_observed=False,
                           stable_stacking_checks=0, stacking_violation_observed=False)
        self.thread = threading.Thread(target=self.sample, daemon=True)
        self.thread.start()
        return self

    def sample(self):
        previous = foreground()
        previous_cursor = cursor()
        while not self.stop.wait(0.02):
            current = foreground()
            if current[1] and current[1] != self.target.pid and previous[1] != self.target.pid:
                if previous[1] and current[1] != previous[1]:
                    self.report["unrelated_pid_switches"] += 1
                if current == previous and current[0]:
                    try:
                        assert_background_stacking(self.target.hwnd, current)
                    except AssertionError:
                        self.report["stacking_violation_observed"] = True
                    else:
                        if foreground() == current:
                            self.report["stable_stacking_checks"] += 1
            previous = current
            position = cursor()
            self.report["cursor_motion_observed"] |= position != previous_cursor
            previous_cursor = position

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        self.report["control_elapsed_seconds"] = round(time.monotonic() - self.started, 2)
        self.report["target_foreground_observed"] = self.target.watch.activated.is_set()


def screenshot(client, path):
    result = client.tool("screenshot", backend="wgc")
    require_success(result)
    frame = result["structuredContent"]
    assert frame["backend"] == "wgc"
    png, = (item for item in result["content"] if item["type"] == "image")
    assert png["mimeType"] == "image/png"
    data = base64.b64decode(png["data"], validate=True)
    with Image.open(io.BytesIO(data), formats=["PNG"]) as source:
        image = source.convert("RGB")
    assert image.size == (frame["geometry"]["width"], frame["geometry"]["height"])
    path.write_bytes(data)
    return frame, image


def require_success(result):
    if result.get("isError"):
        raise RuntimeError(error_text(result))


def error_text(result):
    return next((item["text"] for item in result.get("content", []) if item["type"] == "text"),
                "MCP operation failed")


def baseline(client, output, report):
    report["stage"] = "native_attach"
    status = client.attach(scope="control")
    assert status["attached"] and status["backend"] == "native"
    report["stage"] = "native_inspect"
    observed = client.call("inspect")
    state = observed["state"]
    controls = state["controls"]
    assert not state["truncated"] and not state["sensitive_controls_detected"]
    assert not child_windows(client.fixture.hwnd), "Unexpected native child HWND"
    report["native_child_hwnds"] = 0
    panel_top = client_top(client.fixture.hwnd)
    client_widgets = {"ControlType.Edit", "ControlType.Button", "ControlType.Slider"}
    report["native_control_types"] = sorted({control["type"] for control in controls})
    assert not any(control["type"] in client_widgets and control["bounds"]["y"] >= panel_top
                   for control in controls if control["bounds"]), "Native inspect found a client widget"
    report["native_button_names"] = [control["name"] for control in controls
                                     if control["type"] == "ControlType.Button"]
    report["stage"] = "native_wgc"
    capture, image = screenshot(client, output / "01-native-wgc.png")
    verify_stock_pixels(image)
    report["wgc_size"] = image.size
    button = {"x": 92 + capture["geometry"]["outer_offset_x"],
              "y": 236 + capture["geometry"]["outer_offset_y"]}
    expected_refusals = [
        ("click", button, "Coordinate does not identify a supported child button"),
        ("drag", {"x": 100, "y": 100, "end_x": 200, "end_y": 100},
         "This action requires a compatible cooperative backend"),
        ("type", {"text": "Button"}, "Native typing requires an observed editable control ID"),
    ]
    for action, arguments, expected in expected_refusals:
        report["stage"] = f"native_{action}_refusal"
        observed = client.call("inspect")
        result = client.tool(action, frame=observed["frame"], **arguments)
        assert result.get("isError"), f"Native {action} unexpectedly reported success"
        detail = error_text(result)
        assert expected in detail, f"Unexpected native {action} response: {detail}"
        report[f"native_{action}_refusal"] = detail


def mask(image, rect):
    return image.crop(rect).convert("L").point(lambda value: 255 if value >= 175 else 0)


def same_glyph(left, right):
    left_bounds, right_bounds = left.getbbox(), right.getbbox()
    if not left_bounds or not right_bounds:
        return False
    lhs, rhs = left.crop(left_bounds), right.crop(right_bounds)
    return lhs.size == rhs.size and lhs.tobytes() == rhs.tobytes()


def find_glyph(image, rect, template):
    image_mask = mask(image, rect)
    width, height = template.size
    target = template.tobytes()
    for y in range(image_mask.height - height + 1):
        for x in range(image_mask.width - width + 1):
            if image_mask.crop((x, y, x + width, y + height)).tobytes() == target:
                yield rect[0] + x, rect[1] + y


def verify_counter(before, after):
    digit = (196, 231, 205, 243)
    assert same_glyph(mask(before, digit), mask(before, (161, 184, 168, 197))), "Initial counter was not 0"
    assert same_glyph(mask(after, digit), mask(before, (97, 209, 103, 220))), "Final counter was not 1"


def verify_drag(before, after):
    label = (87, 94, 180, 107)
    title = mask(before, label)
    assert title.getbbox() and not mask(after, label).getbbox(), "Drag did not move the title bar"
    assert mask(after, (87, 344, 180, 357)).tobytes() == title.tobytes(), "Dragged title did not land at expected position"
    original_widgets = before.crop((68, 116, 391, 247))
    moved_widgets = after.crop((68, 366, 391, 497))
    assert moved_widgets.tobytes() == original_widgets.tobytes(), "Static controls did not move with the title"


def verify_input_focus(before, after, tail):
    initial, focused = mask(before, tail), mask(after, tail)
    caret = ImageChops.subtract(focused, initial)
    bounds = caret.getbbox()
    assert bounds is not None, "Text field did not show a caret after click"
    left, top, right, bottom = bounds
    assert right - left <= 2 and bottom - top >= 7, "Text field change did not match a caret"
    assert ImageChops.subtract(initial, focused).getbbox() is None, "Text changed during field focus"


def reject_unchanged(check):
    try:
        check()
    except AssertionError:
        return
    raise AssertionError("Pixel verification incorrectly accepted unchanged evidence")


def verify_stock_pixels(image):
    assert image.width >= 1201 and image.height >= 731, "Stock sample WGC frame is clipped"
    assert image.getpixel((92, 230)) == (39, 73, 114), "Unexpected stock Button position or palette"
    assert mask(image, (72, 232, 115, 242)).getbbox(), "Stock Button label missing in WGC"


def visual(client, output, report):
    report["stage"] = "visual_start"
    frame, start = screenshot(client, output / "01-before.png")
    verify_stock_pixels(start)

    def action(stage, name, **args):
        nonlocal frame
        report["stage"] = stage
        result = client.tool(name, frame=frame["frame"], **args)
        require_success(result)
        details = result["structuredContent"]
        assert details["dispatched"] and not details["verified"]
        report["stages_dispatched"].append(stage)
        telemetry = details["telemetry"]
        report["operation_telemetry"][stage] = {
            key: telemetry[key] for key in ("focus_unchanged", "cursor_samples", "cursor_motion_observed",
                                            "unrelated_foreground_switches")
        }
        frame, image = screenshot(client, output / f"{len(report['stages_dispatched']) + 1:02d}-{stage}.png")
        client.fixture.verify()
        assert_background_stacking(client.fixture.hwnd, foreground())
        return image

    report["stages_dispatched"] = []
    report["operation_telemetry"] = {}
    clicked = action("click", "click", x=92, y=236)
    report["stage"] = "verify_counter"
    verify_counter(start, clicked)
    reject_unchanged(lambda: verify_counter(start, start))
    report["counter_verified"] = [0, 1]
    widgets = action("widgets", "click", x=711, y=196)
    report["stage"] = "verify_widgets_expansion"
    basic_row = (682, 210, 715, 225)
    assert widgets.getpixel((664, 211)) == (21, 22, 23), "Widgets panel did not expand"
    assert mask(widgets, basic_row).getbbox() == (0, 2, 32, 11), "Basic row is not at its expected position"
    basic = action("basic", "click", x=707, y=216)
    report["stage"] = "find_text_input"
    assert same_glyph(mask(basic, (683, 253, 727, 267)), mask(start, (70, 230, 117, 244))), "Basic panel did not expand"
    hello = mask(start, (87, 94, 180, 107))
    hello = hello.crop(hello.getbbox())
    found, = find_glyph(basic, (668, 240, 1000, 500), hello)
    x, y = found
    width, height = hello.size
    assert basic.getpixel((x + width + 8, y + 4)) == (32, 50, 77), "Input field background missing"
    focused = action("focus_input", "click", x=x + width + 8, y=y + 4)
    report["stage"] = "verify_input_focus"
    caret_tail = (x + width, y - 2, x + width + 8, y + height + 3)
    verify_input_focus(basic, focused, caret_tail)
    reject_unchanged(lambda: verify_input_focus(basic, basic, caret_tail))
    report["text_field_caret_verified"] = True
    typed = action("type", "type", text="Button")
    report["stage"] = "verify_text"
    button = mask(start, (70, 230, 117, 244))
    button = button.crop(button.getbbox())
    input_tail = (x + width, y, x + width + button.width + 5, y + height)

    def verify_text(after):
        assert not list(find_glyph(focused, input_tail, button)), "Input already contained Button"
        matches = list(find_glyph(after, input_tail, button))
        assert len(matches) == 1 and matches[0][0] <= x + width + 5, "Input did not append Button"
        assert mask(after, (x, y, x + width, y + height)).tobytes() == hello.tobytes(), "Initial input text changed"
        text_end = matches[0][0] + button.width
        suffix = mask(after, (text_end, y - 2, 1023, y + height + 3)).getbbox()
        if suffix is not None:
            left, top, right, bottom = suffix
            assert left <= 5 and right - left <= 2 and bottom - top >= 7, "Unexpected text after Button"

    verify_text(typed)
    reject_unchanged(lambda: verify_text(focused))
    report["text_appended"] = "Button"
    dragged = action("title_drag", "drag", x=120, y=100, end_x=120, end_y=350)
    report["stage"] = "verify_title_drag"
    verify_drag(typed, dragged)
    reject_unchanged(lambda: verify_drag(typed, typed))
    _, confirmed = screenshot(client, output / "title-drag-persisted.png")
    verify_drag(typed, confirmed)
    report["title_moved_pixels"] = 250
    report["title_drag_persisted"] = True


def run(mode):
    if not __debug__:
        raise SystemExit("Run the Dear ImGui trial without Python optimization so verification assertions are enabled.")
    (BROKER_ROOT / "evidence").mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix=f"imgui-{mode}-", dir=BROKER_ROOT / "evidence"))
    report = {"completed": False, "stage": "launch"}
    try:
        with tempfile.TemporaryDirectory(prefix="AgentFocus-ImGui-") as directory:
            client_type = AttendedImGuiClient if mode == "attended" else ImGuiClient
            with ImGuiTarget(directory) as target, client_type(target) as client:
                try:
                    if mode == "baseline":
                        with DesktopMonitor(target, report):
                            baseline(client, output, report)
                    else:
                        report["stage"] = "visual_attach"
                        delivery = "queued" if mode == "title-drag" else "imgui_win32"
                        report["pointer_delivery"] = delivery
                        status = client.attach(scope="visual_control", pointer_delivery=delivery)
                        assert status["attached"] and status["backend"] == "window_messages"
                        with DesktopMonitor(target, report):
                            visual(client, output, report)
                    target.verify()
                    assert_background_stacking(target.hwnd, foreground())
                finally:
                    report["detached"] = not client.call("detach")["attached"]
            report["completed"] = (report["detached"] and not report["target_foreground_observed"]
                                   and not report["stacking_violation_observed"]
                                   and report["stable_stacking_checks"] > 0
                                   and (mode != "attended" or report["unrelated_pid_switches"] >= 2
                                        and report["cursor_motion_observed"]))
    except Exception as error:
        report["failure"] = str(error) or type(error).__name__
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), **report}))
    return int(not report["completed"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--baseline", dest="mode", action="store_const", const="baseline")
    modes.add_argument("--run", dest="mode", action="store_const", const="run")
    modes.add_argument("--title-drag", dest="mode", action="store_const", const="title-drag",
                       help="diagnose drag using the standard queued delivery")
    modes.add_argument("--attended", dest="mode", action="store_const", const="attended")
    args = parser.parse_args()
    raise SystemExit(run(args.mode))
