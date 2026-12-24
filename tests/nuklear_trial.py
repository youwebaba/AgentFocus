"""Verify stock Nuklear Direct3D 11 through MCP and WGC."""

import argparse
import ctypes as C
import json
from pathlib import Path
import subprocess
import tempfile
import time

from af_windows import (BROKER_ROOT, ENUM, ForegroundWatch, Refused, foreground,
                        identity, process, title, u, window_owner)
from tests.imgui_trial import (Activation, AttendedImGuiClient, DesktopMonitor,
                              child_windows, client_top, mask, require_success, screenshot)
from tests.support import Client, assert_background_stacking

WINDOW_CLASS = "NuklearWindowClass"
WINDOW_TITLE = "Nuklear Direct3D 11 Demo"


def sample_windows(pid):
    handles = []

    @ENUM
    def collect(hwnd, _):
        try:
            if window_owner(hwnd)[1] == pid:
                handles.append(hwnd)
        except Refused:
            pass
        return True

    u.EnumWindows(collect, 0)
    return handles


class NuklearTarget:
    def __init__(self, directory):
        self.directory = directory
        self.exe = (BROKER_ROOT / "build/nuklear/nuklear_d3d11_demo.exe").resolve(strict=True)
        self.watch = None

    def __enter__(self):
        startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
        self.launched = time.time_ns() // 100 + 116444736000000000
        self.proc = subprocess.Popen([str(self.exe)], cwd=self.directory, startupinfo=startup,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        self.pid = self.proc.pid
        try:
            self.watch = ForegroundWatch(self.pid, Activation())
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and self.proc.poll() is None:
                assert foreground()[1] != self.pid and not self.watch.activated.is_set(), "Sample took focus"
                matching = [hwnd for hwnd in sample_windows(self.pid) if title(hwnd) == WINDOW_TITLE]
                if matching:
                    self.hwnd, = matching
                    name = C.create_unicode_buffer(256)
                    created, exe = process(self.pid)
                    assert (u.GetClassNameW(self.hwnd, name, len(name)) and name.value == WINDOW_CLASS
                            and Path(exe) == self.exe and created >= self.launched - 300_000
                            and not u.IsWindowVisible(self.hwnd)), "Unexpected hidden sample identity"
                    # HWND_BOTTOM, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW.
                    if not u.SetWindowPos(self.hwnd, 1, 0, 0, 0, 0, 0x0053):
                        raise RuntimeError("Could not reveal the sample at the bottom without activating it")
                    self.target = identity(self.hwnd, self.pid)
                    self.verify()
                    return self
                time.sleep(0.01)
            raise RuntimeError("Stock Nuklear did not create an eligible background window")
        except BaseException:
            self.__exit__()
            raise

    def verify(self):
        if (self.proc.poll() is not None or foreground()[1] == self.pid or self.watch.activated.is_set()
                or self.target != identity(self.hwnd, self.pid) or self.target.window_class != WINDOW_CLASS
                or Path(self.target.exe) != self.exe or title(self.hwnd) != WINDOW_TITLE
                or self.target.created < self.launched - 300_000
                or [win for win in sample_windows(self.pid) if u.IsWindowVisible(win)] != [self.hwnd]):
            raise Refused("Fresh stock Nuklear identity or background state changed")
        assert_background_stacking(self.hwnd, foreground())

    def __exit__(self, *_):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=5)
        finally:
            if self.watch:
                self.watch.close()


class NuklearClient(Client):
    def _consent(self, target, scope, guard):
        self.fixture.verify()
        if scope != "visual_control":
            raise Refused("Nuklear test authorizes only its scoped visual-control trial")
        return super()._consent(target, scope, guard)


def trial(client, output, report, capture_only, attended):
    report["stage"] = "attach"
    assert not child_windows(client.fixture.hwnd), "Unexpected native child HWND"
    report["native_child_hwnds"] = 0
    status = client.attach(scope="visual_control")
    assert status["attached"] and status["backend"] == "window_messages"
    started = time.monotonic()
    try:
        with DesktopMonitor(client.fixture, report):
            state = client.call("inspect")["state"]
            assert not state["truncated"] and not state["sensitive_controls_detected"]
            client_edge = client_top(client.fixture.hwnd)
            widgets = {"ControlType.Edit", "ControlType.Button", "ControlType.Slider"}
            assert not any(control["type"] in widgets and control["bounds"]["y"] >= client_edge
                           for control in state["controls"] if control["bounds"])
            report["native_client_widgets"] = 0
            report["stage"] = "initial_capture"
            time.sleep(0.5)
            frame, image = screenshot(client, output / "01-before.png")
            report["wgc_size"] = image.size
            client.fixture.verify()
            if not capture_only:
                exercise(client, output, report, frame, image, attended)
    finally:
        report["control_elapsed_seconds"] = round(time.monotonic() - started, 2)
        report["target_activation_observed"] = client.fixture.watch.activated.is_set()


def glyphs(image, rect):
    pixels = mask(image, rect)
    bounds = pixels.getbbox()
    return None if bounds is None else (pixels.crop(bounds).size, pixels.crop(bounds).tobytes())


def verify_widgets_text(image, offset=0):
    reference = glyphs(image, (37 + offset, 131, 92 + offset, 147))
    text = glyphs(image, (164 + offset, 335, 215 + offset, 351))
    suffix = mask(image, (215 + offset, 334, 309 + offset, 351)).getbbox()
    assert reference is not None and text == reference, "Default field glyphs do not match Widgets"
    assert suffix is None or suffix == (0, 2, 4, 15), "Unexpected text after Widgets"


def exercise(client, output, report, frame, image, attended):
    assert image.size == (802, 632), "Unexpected Nuklear frame size"
    report["stages_dispatched"] = []

    def action(stage, name, **args):
        nonlocal frame
        report["stage"] = stage
        if attended and name != "type":
            time.sleep(0.8)
        result = client.tool(name, frame=frame["frame"], **args)
        require_success(result)
        assert result["structuredContent"]["dispatched"] and not result["structuredContent"]["verified"]
        report["stages_dispatched"].append(stage)
        frame, captured = screenshot(
            client, output / f"{len(report['stages_dispatched']) + 1:02d}-{stage}.png"
        )
        client.fixture.verify()
        return captured

    checked = action("checkbox", "click", x=284, y=88)
    core = (282, 86, 287, 91)
    assert image.crop(core).tobytes() != checked.crop(core).tobytes(), "Checkbox did not change"
    report["checkbox_changed"] = True

    dragged = action("slider", "drag", x=247, y=88, end_x=266, end_y=88)
    left = (242, 80, 251, 96)
    right = (260, 80, 271, 96)
    assert (checked.crop(left).tobytes() != dragged.crop(left).tobytes()
            and checked.crop(right).tobytes() != dragged.crop(right).tobytes()), "Slider did not move"
    report["slider_changed"] = True

    expanded = action("widgets", "click", x=27, y=140)
    label = (47, 310, 76, 321)
    assert not mask(dragged, label).getbbox() and mask(expanded, label).getbbox(), "Widgets did not expand"
    report["widgets_expanded"] = True
    assert expanded.getpixel((284, 88)) == (100, 100, 100), "Checkbox did not stay checked"

    inputs = action("input", "click", x=37, y=315)
    assert (expanded.getpixel((161, 343)) == (45, 45, 45)
            and inputs.getpixel((161, 343)) == (51, 51, 51)
            and inputs.getpixel((175, 343)) == (38, 38, 38)), "Input tree did not expose the Default edit field"
    report["input_expanded"] = True

    focus = action("field-focus", "click", x=204, y=343)
    field = (160, 334, 309, 351)
    assert (mask(inputs, field).getbbox() is None
            and mask(focus, field).getbbox() == (6, 2, 10, 15)), "Default field did not show its caret"
    report["default_field_focused"] = True
    typed = action("text", "type", text="Widgets")
    report["stage"] = "verify_text"
    verify_widgets_text(typed)
    report["default_field_exact_text"] = "Widgets"

    moved = action("panel-drag", "drag", x=360, y=56, end_x=535, end_y=56)
    report["stage"] = "verify_panel_drag"
    heading = mask(typed, (19, 46, 84, 64))
    assert heading.getbbox() and not mask(moved, (19, 46, 84, 64)).getbbox(), "Original Overview title did not move"
    assert heading.tobytes() == mask(moved, (194, 46, 259, 64)).tobytes(), "Dragged title missed its destination"
    assert moved.getpixel((459, 88)) == (100, 100, 100), "Checked control did not move with its panel"
    verify_widgets_text(moved, offset=175)
    report["overview_moved_pixels"] = 175


def finish_report(report):
    active_use = report.get("unrelated_pid_switches", 0) >= 2 and bool(report.get("cursor_motion_observed"))
    report["active_use_verified"] = active_use
    if "failure" not in report:
        if not report.get("detached"):
            report["failure"] = "Attachment did not detach"
        elif (report.get("target_activation_observed") is not False
              or report.get("target_foreground_observed") is not False):
            report["failure"] = "Target activation or foreground occupancy was observed"
        elif report.get("stacking_violation_observed") is not False or report.get("stable_stacking_checks", 0) <= 0:
            report["failure"] = "Background stacking could not be verified"
    if "failure" in report:
        report["outcome"] = "failed"
    elif report["attended"] and not active_use:
        report["outcome"] = "inconclusive"
        report["inconclusive_reason"] = "Observed fewer than two unrelated process transitions or no cursor motion"
    else:
        report["outcome"] = "passed"
    report["completed"] = report["outcome"] == "passed"


def run(capture_only, attended):
    if not __debug__:
        raise SystemExit("Run the Nuklear trial without Python optimization so verification assertions are enabled.")
    evidence = BROKER_ROOT / "evidence"
    evidence.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="nuklear-", dir=evidence))
    report = {"completed": False, "stage": "launch", "attended": attended}
    try:
        with tempfile.TemporaryDirectory(prefix="AgentFocus-Nuklear-") as directory:
            client_type = AttendedImGuiClient if attended else NuklearClient
            with NuklearTarget(directory) as target, client_type(target) as client:
                try:
                    trial(client, output, report, capture_only, attended)
                    target.verify()
                finally:
                    report["detached"] = not client.call("detach")["attached"]
    except Exception as error:
        report["failure"] = str(error) or type(error).__name__
    finish_report(report)
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), **report}))
    return int(not report["completed"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-disposable-trial", action="store_true", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--capture-only", action="store_true")
    modes.add_argument("--attended", action="store_true")
    options = parser.parse_args()
    raise SystemExit(run(options.capture_only, options.attended))
