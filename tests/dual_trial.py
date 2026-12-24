"""Exercise two stock background demo windows concurrently through one MCP connection."""

import argparse
import base64
from contextlib import contextmanager
import io
import json
from pathlib import Path
import tempfile
import threading
import time

from PIL import Image

from af_broker import Broker
from af_computer import ComputerBroker
from af_windows import BROKER_ROOT, Refused
from tests.attended import ToolRefused
from tests.computer_trial import (FixtureClient, FixturePanel, attended_consent, desktop_watch,
                                  perform)
from tests.imgui_trial import (ImGuiTarget, child_windows, client_top, find_glyph, mask, same_glyph,
                               verify_counter, verify_drag, verify_input_focus, verify_stock_pixels)
from tests.nuklear_trial import NuklearTarget, verify_widgets_text


DEMOS = ("imgui", "nuklear")
POINTER_MODES = ("imgui_win32", "synchronous")
MEASURED_TOOLS = ("screenshot", "click", "type", "drag")


@contextmanager
def demo_consent(demos, report):
    expected_exes = (BROKER_ROOT / "build/imgui/example_win32_directx11.exe",
                     BROKER_ROOT / "build/nuklear/nuklear_d3d11_demo.exe")
    owners = {(demo.hwnd, demo.pid): (demo, name, mode)
              for demo, name, mode in zip(demos, DEMOS, POINTER_MODES, strict=True)}
    if (len({demo.pid for demo in demos}) != 2 or type(demos[0]) is not ImGuiTarget
            or type(demos[1]) is not NuklearTarget or tuple(demo.exe for demo in demos) != expected_exes):
        raise Refused("Test consent requires the two locally built stock demos")

    panels = []
    dispatches = {name: {tool: [] for tool in MEASURED_TOOLS} for name in DEMOS}
    measuring = threading.Event()

    def panel_factory(_guard):
        panel = FixturePanel("ALLOW")
        panels.append(panel)
        return panel

    class DemoBroker(Broker):
        def attach(self, hwnd, pid, scope, pointer_delivery="synchronous"):
            if (hwnd, pid) not in owners:
                raise Refused("Test consent accepts only the exact new demo windows")
            demo, name, mode = owners[(hwnd, pid)]
            if pid != demo.proc.pid or scope != "visual_control" or pointer_delivery != mode:
                raise Refused("Test consent requires the expected demo scope and delivery")
            demo.verify()
            self.demo_name = name
            return super().attach(hwnd, pid, scope, pointer_delivery)

        def dispatch(self, name, args):
            if not measuring.is_set() or name not in MEASURED_TOOLS:
                return super().dispatch(name, args)
            started = time.monotonic()
            try:
                return super().dispatch(name, args)
            finally:
                dispatches[self.demo_name][name].append((started, time.monotonic(), threading.get_ident()))

    with FixtureClient(ComputerBroker(panel_factory=panel_factory, child_factory=DemoBroker)) as client:
        def request(name, **args):
            if name == "parallel":
                measuring.set()
            try:
                return client.tool(name, **args)
            finally:
                measuring.clear()

        yield request

    assert len(panels) == 1 and panels[0].closed, "Expected exactly one closed test consent panel"
    report["test_consent_panels"] = len(panels)
    overlaps = report["dispatch_overlap_ms"] = {}
    for tool in MEASURED_TOOLS:
        overlaps[tool] = []
        for left, right in zip(dispatches["imgui"][tool], dispatches["nuklear"][tool], strict=True):
            overlap = min(left[1], right[1]) - max(left[0], right[0])
            assert left[2] != right[2] and overlap > 0, f"Parallel {tool} dispatches did not overlap"
            overlaps[tool].append(round(overlap * 1000, 3))
        assert overlaps[tool], f"Did not measure parallel {tool}"


def paired(request, name, targets, *args):
    operations = [{"name": name, "arguments": {"target_id": target, **arguments}}
                  for target, arguments in zip(targets, args, strict=True)]
    reply = perform(request, "parallel", operations=operations)
    rows = reply["structuredContent"]["results"]
    assert [(row["target_id"], row["name"]) for row in rows] == [(target, name) for target in targets], (
        "Parallel reply did not preserve target order")
    failures = [f"{demo}: {row['error']} (unknown={row.get('unknown', False)})"
                for demo, row in zip(DEMOS, rows, strict=True) if "error" in row]
    if failures:
        raise RuntimeError(f"Parallel {name} failed. " + ", ".join(failures))
    results = [row["result"] for row in rows]
    for result in results:
        telemetry = result["telemetry"]
        assert not telemetry["target_foreground_observed"] and not telemetry["guard_revoked"], (
            "A demo operation reported activation or revocation")
    return results, reply["content"]


def capture_image(frame, block, path):
    assert frame["backend"] == "wgc" and (block["type"], block["mimeType"]) == ("image", "image/png"), (
        "Screenshot response did not map to a WGC PNG")
    with Image.open(io.BytesIO(base64.b64decode(block["data"], validate=True)), formats=["PNG"]) as source:
        image = source.convert("RGB")
    shape = frame["geometry"]
    assert image.size == (shape["width"], shape["height"]), "Screenshot geometry did not match WGC image"
    image.save(path)
    return image


def capture(request, targets, output, stage):
    frames, content = paired(request, "screenshot", targets, {"backend": "wgc"}, {"backend": "wgc"})
    assert {frame["image_content_index"] for frame in frames} == {0, 1}, "Invalid pair of MCP image indices"
    assert frames[0]["frame"] != frames[1]["frame"], "WGC returned a shared frame token"
    return frames, [capture_image(frame, content[frame["image_content_index"]], output / f"{stage}-{demo}.png")
                    for demo, frame in zip(DEMOS, frames, strict=True)]


def focus_editor(request, target, observed, path, x, y):
    clicked = perform(request, "click", target_id=target, frame=observed["frame"], x=x, y=y)["structuredContent"]
    assert clicked["dispatched"] and not clicked["verified"], "Unexpected editor focus dispatch status"
    assert not clicked["telemetry"]["target_foreground_observed"] and not clicked["telemetry"]["guard_revoked"], (
        "The editor focus operation reported activation or revocation")
    # Start the first WGC observation without waiting for the other app's click or WGC worker.
    captured = perform(request, "screenshot", target_id=target, backend="wgc")
    fresh = captured["structuredContent"]
    png, = (block for block in captured["content"] if block["type"] == "image")
    return fresh, capture_image(fresh, png, path)


def attach(request, demos, grant, targets):
    for demo, mode in zip(demos, POINTER_MODES, strict=True):
        demo.verify()
        windows = perform(request, "discover", pid=demo.pid)["structuredContent"]["windows"]
        assert [(row["hwnd"], row["pid"]) for row in windows] == [(demo.hwnd, demo.pid)], (
            "Discover did not return the exact newly launched demo window")
        status = perform(request, "attach", access_id=grant["access_id"], pid=demo.pid, hwnd=demo.hwnd,
                         scope="visual_control", pointer_delivery=mode)["structuredContent"]
        targets.append(status["target_id"])
        assert (status["attached"] and status["hwnd"] == demo.hwnd and status["pid"] == demo.pid
                and status["scope"] == "visual_control" and status["backend"] == "window_messages"
                and status["pointer_delivery"] == mode), "Unexpected demo attachment"
    overview = perform(request, "status")["structuredContent"]
    assert len(set(targets)) == 2 and {row["target_id"] for row in overview["targets"]} == set(targets), (
        "One Computer Access grant did not report both targets")


def verify_native_readback(request, targets, demos):
    states, _ = paired(request, "inspect", targets, {}, {})
    for demo, result in zip(demos, states, strict=True):
        assert not child_windows(demo.hwnd), "A stock demo exposed a native child HWND"
        state = result["state"]
        assert not state["truncated"] and not state["sensitive_controls_detected"], "Unsafe UIA inspection"
        edge = client_top(demo.hwnd)
        widgets = {"ControlType.Edit", "ControlType.Button", "ControlType.Slider"}
        assert not any(control["type"] in widgets and control["bounds"]["y"] >= edge
                       for control in state["controls"] if control["bounds"]), "Unexpected native client widget"


def verify_imgui_text(start, focused, typed, text_origin, hello):
    x, y = text_origin
    width, height = hello.size
    button = mask(start, (70, 230, 117, 244))
    button = button.crop(button.getbbox())
    tail = (x + width, y, x + width + button.width + 5, y + height)
    assert not list(find_glyph(focused, tail, button)), "Dear ImGui input already contained Button"
    matches = list(find_glyph(typed, tail, button))
    assert len(matches) == 1 and matches[0][0] <= x + width + 5, "Dear ImGui input did not append Button"
    assert mask(typed, (x, y, x + width, y + height)).tobytes() == hello.tobytes(), "Initial input text changed"
    text_end = matches[0][0] + button.width
    suffix = mask(typed, (text_end, y - 2, 1023, y + height + 3)).getbbox()
    if suffix:
        left, top, right, bottom = suffix
        assert left <= 5 and right - left <= 2 and bottom - top >= 7, "Unexpected text after Button"


def verify_nuklear_drag(before, after):
    heading = mask(before, (19, 46, 84, 64))
    assert heading.getbbox() and not mask(after, (19, 46, 84, 64)).getbbox(), "Original Overview title did not move"
    assert heading.tobytes() == mask(after, (194, 46, 259, 64)).tobytes(), "Nuklear title missed its destination"
    assert after.getpixel((459, 88)) == (100, 100, 100), "Checked control did not move with its panel"
    verify_widgets_text(after, offset=175)


def exercise(request, demos, targets, output, report, attended):
    report["stage"] = "parallel_native_inspect"
    verify_native_readback(request, targets, demos)
    report["native_client_widgets"] = [0, 0]
    report["stage"] = "initial_screenshots"
    time.sleep(0.5)
    frames, (imgui_start, nuklear_start) = capture(request, targets, output, "00-start")
    verify_stock_pixels(imgui_start)
    assert nuklear_start.size == (802, 632), "Unexpected Nuklear frame size"

    telemetry = report["dispatch_telemetry"] = {}

    def action(stage, tool, imgui, nuklear):
        nonlocal frames
        report["stage"] = stage
        if attended and tool != "type":
            time.sleep(1.2)
        arguments = [{"frame": frame["frame"], **data} for frame, data in zip(frames, (imgui, nuklear), strict=True)]
        results, _ = paired(request, tool, targets, *arguments)
        for result in results:
            assert result["dispatched"] and not result["verified"], "Unexpected window-message dispatch status"
        telemetry[stage] = {
            demo: {key: result["telemetry"][key] for key in ("cursor_motion_observed", "unrelated_foreground_switches")}
            for demo, result in zip(DEMOS, results, strict=True)
        }
        report["stage"] = f"{stage}_wgc_readback"
        frames, images = capture(request, targets, output, stage)
        for demo in demos:
            demo.verify()
        return images

    counted, checked = action("01-button-and-checkbox", "click", {"x": 92, "y": 236}, {"x": 284, "y": 88})
    verify_counter(imgui_start, counted)
    core = (282, 86, 287, 91)
    assert nuklear_start.crop(core).tobytes() != checked.crop(core).tobytes(), "Nuklear checkbox did not change"
    report["imgui_counter"] = [0, 1]
    report["nuklear_checkbox_checked"] = True

    imgui_widgets, nuklear_widgets = action("02-expand-widgets", "click", {"x": 711, "y": 196}, {"x": 27, "y": 140})
    assert imgui_widgets.getpixel((664, 211)) == (21, 22, 23), "Dear ImGui Widgets did not expand"
    assert mask(imgui_widgets, (682, 210, 715, 225)).getbbox() == (0, 2, 32, 11), "Dear ImGui Basic row missing"
    label = (47, 310, 76, 321)
    assert not mask(checked, label).getbbox() and mask(nuklear_widgets, label).getbbox(), "Nuklear Widgets did not expand"

    imgui_basic, nuklear_input = action("03-expand-inputs", "click", {"x": 707, "y": 216}, {"x": 37, "y": 315})
    assert same_glyph(mask(imgui_basic, (683, 253, 727, 267)), mask(imgui_start, (70, 230, 117, 244))), (
        "Dear ImGui Basic did not expand")
    assert (nuklear_widgets.getpixel((161, 343)) == (45, 45, 45)
            and nuklear_input.getpixel((161, 343)) == (51, 51, 51)
            and nuklear_input.getpixel((175, 343)) == (38, 38, 38)), "Nuklear Default editor did not appear"
    hello = mask(imgui_start, (87, 94, 180, 107))
    hello = hello.crop(hello.getbbox())
    text_origin, = find_glyph(imgui_basic, (668, 240, 1000, 500), hello)
    x, y = text_origin
    width, height = hello.size
    assert imgui_basic.getpixel((x + width + 8, y + 4)) == (32, 50, 77), "Dear ImGui editor did not appear"

    report["stage"] = "04-focus-nuklear-editor"
    frames[1], nuklear_focus = focus_editor(request, targets[1], frames[1], output / "04-focus-nuklear.png", 204, 343)
    field = (160, 334, 309, 351)
    assert (mask(nuklear_input, field).getbbox() is None
            and mask(nuklear_focus, field).getbbox() == (6, 2, 10, 15)), "Nuklear editor did not show its caret"
    report["stage"] = "04-focus-imgui-editor"
    frames[0], imgui_focus = focus_editor(request, targets[0], frames[0], output / "04-focus-imgui.png",
                                        x + width + 8, y + 4)
    verify_input_focus(imgui_basic, imgui_focus, (x + width, y - 2, x + width + 8, y + height + 3))
    report["both_carets_verified"] = True

    imgui_typed, nuklear_typed = action("05-type-distinct-text", "type", {"text": "Button"}, {"text": "Widgets"})
    verify_imgui_text(imgui_start, imgui_focus, imgui_typed, text_origin, hello)
    verify_widgets_text(nuklear_typed)
    report["verified_text"] = {"imgui_appended": "Button", "nuklear_exact": "Widgets"}

    imgui_moved, nuklear_moved = action("06-drag-inner-panels", "drag",
                                      {"x": 120, "y": 100, "end_x": 120, "end_y": 350},
                                      {"x": 360, "y": 56, "end_x": 535, "end_y": 56})
    verify_drag(imgui_typed, imgui_moved)
    verify_nuklear_drag(nuklear_typed, nuklear_moved)
    report["stage"] = "verify_persistence"
    _, (imgui_final, nuklear_final) = capture(request, targets, output, "07-persisted")
    verify_drag(imgui_typed, imgui_final)
    verify_counter(imgui_start, imgui_final.crop((0, 250, imgui_final.width, imgui_final.height)))
    verify_nuklear_drag(nuklear_typed, nuklear_final)
    # Losing editor focus during a drag clears its caret, so use the original pre-click frame as the text baseline.
    verify_imgui_text(imgui_start, imgui_basic, imgui_final, text_origin, hello)
    report["panel_drag_pixels"] = {"imgui_down": 250, "nuklear_right": 175}
    report["drag_and_inputs_persisted"] = True
    report["verified_wgc_frames"] = len(list(output.glob("*.png")))


def release(request, targets, report):
    detached = []
    try:
        for name, target in zip(DEMOS, targets):
            result = request("detach", target_id=target)
            if not result.get("isError") and result["structuredContent"]["attached"] is False:
                detached.append(name)
        report["individually_detached"] = detached
    finally:
        ended = perform(request, "detach")["structuredContent"]
        status = perform(request, "status")["structuredContent"]
        report["computer_access_ended"] = not any(row.get("attached") or row.get("computer_access")
                                                  for row in (ended, status))


def trial(demos, report, output, attended):
    consent = attended_consent(demos) if attended else demo_consent(demos, report)
    with consent as request:
        report["stage"] = "computer_access"
        grant = perform(request, "computer_access")["structuredContent"]
        targets = []
        try:
            assert grant["computer_access"] and not grant["remembered"] and not grant["targets"], (
                "Expected one fresh, nonpersistent Computer Access grant")
            if attended:
                print("Approved. Use your other apps normally now. Keep both stock demo windows behind them.", flush=True)
            started = time.monotonic()
            with desktop_watch(demos, report) as check:
                def guarded(name, **args):
                    check()
                    return request(name, **args)

                report["stage"] = "attach_exact_demos"
                attach(guarded, demos, grant, targets)
                exercise(guarded, demos, targets, output, report, attended)
                report["active_seconds"] = round(time.monotonic() - started, 3)
        finally:
            release(request, targets, report)
        assert report["individually_detached"] == list(DEMOS) and report["computer_access_ended"], (
            "The individual attachments and connection grant did not all detach cleanly")
        assert all(not demo.watch.activated.is_set() for demo in demos), "A stock demo entered the foreground"


def run(attended):
    if not __debug__:
        raise SystemExit("Run without Python optimization so verification assertions are enabled.")
    evidence = BROKER_ROOT / "evidence"
    evidence.mkdir(exist_ok=True)
    mode = "attended" if attended else "demo-only"
    output = Path(tempfile.mkdtemp(prefix=f"dual-{mode}-", dir=evidence))
    report = {"mode": mode, "outcome": "failed", "stage": "launch"}
    try:
        with tempfile.TemporaryDirectory(prefix="AgentFocus-Dual-") as directory:
            with ImGuiTarget(directory) as imgui, NuklearTarget(directory) as nuklear:
                trial((imgui, nuklear), report, output, attended)
        desktop = report["desktop"]
        active = desktop["unrelated_pid_switches"] >= 2 and desktop["cursor_motion_observed"]
        report["active_use_verified"] = active
        report["actions_verified"] = True
        report["stage"] = "complete"
        report["outcome"] = "inconclusive" if attended and not active else "passed"
    except ToolRefused as error:
        report["failure"] = f"{error.name} refused. {error.detail}"
    except Exception as error:
        report["failure"] = str(error) or type(error).__name__
    finally:
        (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"output": str(output), **report}), flush=True)
    return int(report["outcome"] != "passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--run", action="store_true", help="Use test approval restricted to the freshly spawned demos")
    modes.add_argument("--attended", action="store_true", help="Require the user to choose Allow once")
    raise SystemExit(run(parser.parse_args().attended))
