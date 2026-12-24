"""Verify Computer Access on two disposable Windows fixtures through one MCP connection."""

import argparse
import base64
from contextlib import contextmanager
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from af_broker import Broker
from af_computer import ComputerBroker
from af_windows import Refused, cursor, foreground, identity
from tests.attended import ProductionClient, ToolRefused, control
from tests.support import Client, Fixture, FixtureConsent, assert_background_stacking
from tests.test_native import point


MODES = ("native", "canvas")
NATIVE_TEXT = "Native text verified"
CANVAS_TEXT = "Canvas text verified"
CANVAS_MARKER = (315, 111)
CANVAS_MARKER_COLOR = (109, 65, 153)


class FixturePanel(FixtureConsent):
    def update(self, _targets):
        pass


class FixtureClient(Client):
    def __init__(self, broker):
        self.broker = broker
        self.sequence = 0


@contextmanager
def simulated_consent(fixtures, report):
    owners = {(fixture.hwnd, fixture.pid): fixture for fixture in fixtures}
    if (len(owners) != 2 or {fixture.exe.name for fixture in fixtures} != {"Fixture.exe", "CanvasFixture.exe"}
            or any(fixture.exe.parent != ROOT / "bin" for fixture in fixtures)):
        raise Refused("Test authorization requires the two bundled fixtures")
    panels = []
    writes = {}
    barrier = threading.Barrier(2, timeout=3)

    def panel_factory(_guard):
        panel = FixturePanel("ALLOW")
        panels.append(panel)
        return panel

    class FixtureBroker(Broker):
        def attach(self, hwnd, pid, scope, pointer_delivery="synchronous"):
            fixture = owners.get((hwnd, pid))
            if (fixture is None or fixture.proc.poll() is not None or pid != fixture.proc.pid
                    or identity(hwnd, pid) != fixture.target or Path(fixture.target.exe) != fixture.exe
                    or scope != "control" or pointer_delivery != "synchronous"):
                raise Refused("Test authorization accepts only exact, freshly launched fixtures")
            self.fixture_name = fixture.exe.name
            return super().attach(hwnd, pid, scope, pointer_delivery)

        def dispatch(self, name, args):
            if name != "type":
                return super().dispatch(name, args)
            barrier.wait()
            entered = time.monotonic()
            try:
                return super().dispatch(name, args)
            finally:
                writes[self.fixture_name] = (entered, time.monotonic(), threading.get_ident())

    with FixtureClient(ComputerBroker(panel_factory=panel_factory, child_factory=FixtureBroker)) as client:
        yield client.tool
    if len(writes) != 2 or len({entry[2] for entry in writes.values()}) != 2:
        raise RuntimeError("The two child dispatches did not overlap on separate threads")
    overlap = min(entry[1] for entry in writes.values()) - max(entry[0] for entry in writes.values())
    if overlap <= 0:
        raise RuntimeError("The two child dispatches did not overlap on separate threads")
    if len(panels) != 1 or not panels[0].closed:
        raise RuntimeError("The test connection did not open and close exactly one approval panel")
    report["type_dispatch_overlap_ms"] = round(overlap * 1000, 3)
    report["approval_panel_count"] = len(panels)


@contextmanager
def attended_consent(fixtures):
    pids = {fixture.pid for fixture in fixtures}

    def check_foreground():
        if foreground()[1] in pids:
            raise RuntimeError("A disposable fixture entered the foreground")

    with ProductionClient(time.monotonic() + 120, check_foreground) as client:
        initialized = client.request("initialize", {
            "protocolVersion": "2025-11-25", "clientInfo": {"name": "computer-trial", "version": "1"},
            "capabilities": {},
        })
        if initialized["serverInfo"]["name"] != "AgentFocus":
            raise RuntimeError("Unexpected MCP server")
        client.send("notifications/initialized", {})

        def request(name, **arguments):
            return client.request("tools/call", {"name": name, "arguments": arguments},
                                  timeout=65 if name == "computer_access" else 15)

        print("Choose Allow once in the Windows Computer Access panel. Leave both fixtures in the background.",
              flush=True)
        yield request


@contextmanager
def desktop_watch(fixtures, report):
    stop = threading.Event()
    pids = {fixture.pid for fixture in fixtures}
    desktop = report["desktop"] = dict(samples=0, unrelated_pid_switches=0, cursor_motion_observed=False,
                                      target_foreground_observed=False, stacking_checks=0,
                                      stacking_violation_observed=False)

    def sample():
        previous_foreground = foreground()
        previous_pid = previous_foreground[1]
        previous_cursor = cursor()
        while not stop.is_set():
            current = foreground()
            _, pid = current
            desktop["samples"] += 1
            if pid in pids:
                desktop["target_foreground_observed"] = True
            elif pid:
                if previous_pid and previous_pid != pid:
                    desktop["unrelated_pid_switches"] += 1
                previous_pid = pid
            reference = current if current == previous_foreground and all(current) and pid not in pids else None
            try:
                for fixture in fixtures:
                    assert_background_stacking(fixture.hwnd, reference)
                    if reference and current == foreground():
                        desktop["stacking_checks"] += 1
            except AssertionError:
                desktop["stacking_violation_observed"] = True
            previous_foreground = current
            position = cursor()
            desktop["cursor_motion_observed"] |= position != previous_cursor
            previous_cursor = position
            stop.wait(0.02)

    def check():
        if desktop["target_foreground_observed"] or desktop["stacking_violation_observed"]:
            raise RuntimeError("A fixture became foreground or violated background stacking")

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield check
    finally:
        stop.set()
        thread.join()
    check()
    if not desktop["stacking_checks"]:
        raise RuntimeError("No stable foreground window was available to verify background stacking")


def perform(request, name, **arguments):
    response = request(name, **arguments)
    if response.get("isError"):
        raise ToolRefused(name, response)
    return response


def batch(request, name, targets, *arguments):
    operations = [{"name": name, "arguments": {"target_id": target, **args}}
                  for target, args in zip(targets, arguments, strict=True)]
    response = perform(request, "parallel", operations=operations)
    rows = response["structuredContent"]["results"]
    if [(row["target_id"], row["name"]) for row in rows] != [(target, name) for target in targets]:
        raise RuntimeError("Parallel reply did not retain target and operation order")
    for role, row in zip(MODES, rows, strict=True):
        if "error" in row:
            raise RuntimeError(f"Parallel {name} failed for the {role} fixture: {row['error']}")
        telemetry = row["result"]["telemetry"]
        if telemetry["target_foreground_observed"] or telemetry["guard_revoked"]:
            raise RuntimeError("A fixture operation reported activation or revocation")
    return [row["result"] for row in rows], response["content"]


def wgc_frames(request, targets, output, stage):
    results, content = batch(request, "screenshot", targets, {"backend": "wgc"}, {"backend": "wgc"})
    if len({result["image_content_index"] for result in results}) != 2:
        raise RuntimeError("Parallel screenshots share an MCP image index")
    images = []
    for role, result in zip(MODES, results, strict=True):
        block = content[result["image_content_index"]]
        if result["backend"] != "wgc" or (block["type"], block["mimeType"]) != ("image", "image/png"):
            raise RuntimeError("Screenshot mapping did not resolve to WGC PNG content")
        with Image.open(io.BytesIO(base64.b64decode(block["data"], validate=True)), formats=["PNG"]) as png:
            image = png.convert("RGB")
        geometry = result["geometry"]
        if image.size != (geometry["width"], geometry["height"]) or all(lo == hi for lo, hi in image.getextrema()):
            raise RuntimeError("Screenshot pixels do not match the declared geometry or are uniform")
        image.save(output / f"{role}-{stage}.png")
        images.append(image)
    return results, images


def frame_point(frame, xy):
    geometry = frame["geometry"]
    return xy[0] - geometry["outer_offset_x"], xy[1] - geometry["outer_offset_y"]


def trial(request, grant, fixtures, report, output):
    def call(name, **arguments):
        return perform(request, name, **arguments)["structuredContent"]

    report["stage"] = "attach"
    targets = []
    for fixture in fixtures:
        windows = call("discover", pid=fixture.pid)["windows"]
        if len(windows) != 1 or (windows[0]["pid"], windows[0]["hwnd"]) != (fixture.pid, fixture.hwnd):
            raise RuntimeError("The disposable fixture did not resolve to its exact process and window")
        attached = call("attach", access_id=grant["access_id"], hwnd=fixture.hwnd, pid=fixture.pid, scope="control")
        if not attached["attached"] or (attached["pid"], attached["hwnd"]) != (fixture.pid, fixture.hwnd):
            raise RuntimeError("The newly attached target did not match the fixture")
        targets.append(attached["target_id"])
    native, canvas = targets
    if native == canvas or {row["target_id"] for row in call("status")["targets"]} != set(targets):
        raise RuntimeError("One connection did not report both independently attached fixtures")
    if not request("inspect").get("isError"):
        raise RuntimeError("A Computer Access observation accepted implicit routing")

    report["stage"] = "screenshots_before"
    before_frames, before_images = wgc_frames(request, targets, output, "before")
    report["stage"] = "parallel_inspect_and_type"
    (n_frame, c_frame), _ = batch(request, "inspect", targets, {}, {})
    edit = control(n_frame, "Fixture input")
    if edit["value"] != "original" or c_frame["state"]["revision"] != 0:
        raise RuntimeError("The fixture state was already modified")
    batch(request, "type", targets, {"frame": n_frame["frame"], "id": edit["id"], "text": NATIVE_TEXT},
          {"frame": c_frame["frame"], "text": CANVAS_TEXT})
    n_frame = call("inspect", target_id=native)
    c_frame = call("inspect", target_id=canvas)
    if control(n_frame, "Fixture input")["value"] != NATIVE_TEXT or c_frame["state"]["text"] != CANVAS_TEXT:
        raise RuntimeError("Independent text readback did not match both different inputs")
    report["distinct_text_readbacks"] = True

    report["stage"] = "parallel_click"
    x, y = CANVAS_MARKER
    batch(request, "click", targets, {"frame": n_frame["frame"], **point(control(n_frame, "Apply fixture"))},
          {"frame": c_frame["frame"], "x": x, "y": y})
    applied = control(call("inspect", target_id=native), "Applied: " + NATIVE_TEXT)
    if call("inspect", target_id=canvas)["state"]["marker"] != list(CANVAS_MARKER):
        raise RuntimeError("Independent canvas click readback did not match the marker")
    report["apply_and_canvas_marker_readbacks"] = True

    report["stage"] = "screenshots_after"
    after_frames, after_images = wgc_frames(request, targets, output, "after")
    before_marker = before_images[1].getpixel(frame_point(before_frames[1], CANVAS_MARKER))
    after_marker = after_images[1].getpixel(frame_point(after_frames[1], CANVAS_MARKER))
    bounds = applied["bounds"]
    top_left = frame_point(after_frames[0], (bounds["x"], bounds["y"]))
    bottom_right = (top_left[0] + bounds["width"], top_left[1] + bounds["height"])
    label_difference = ImageChops.difference(before_images[0], after_images[0]).crop((*top_left, *bottom_right))
    if before_marker == after_marker or after_marker != CANVAS_MARKER_COLOR or not label_difference.getbbox():
        raise RuntimeError("Mapped WGC pixels did not show the native label and canvas marker updates")
    report["verified_wgc_frames"] = 4

    report["stage"] = "detach"
    if call("detach", target_id=native)["attached"] or not request("inspect", target_id=native).get("isError"):
        raise RuntimeError("The detached target remained usable")
    if call("inspect", target_id=canvas)["state"]["text"] != CANVAS_TEXT:
        raise RuntimeError("Detaching one target changed the other")
    report["single_detach_verified"] = True
    if call("detach")["attached"] or call("status").get("computer_access"):
        raise RuntimeError("Global detach left Computer Access active")
    if not request("inspect", target_id=canvas).get("isError"):
        raise RuntimeError("Global detach left a target usable")
    report["global_detach_verified"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--run", action="store_true", help="Use authorization limited to these two fixtures")
    modes.add_argument("--attended", action="store_true", help="Require a human to choose Allow once")
    args = parser.parse_args()
    report = {"mode": "attended" if args.attended else "fixture-only", "passed": False, "stage": "launch"}
    evidence = ROOT / "evidence"
    evidence.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="computer-access-", dir=evidence))
    try:
        with Fixture() as native, Fixture("CanvasFixture.exe") as canvas:
            fixtures = (native, canvas)
            consent = attended_consent(fixtures) if args.attended else simulated_consent(fixtures, report)
            with consent as request:
                report["stage"] = "consent"
                grant = perform(request, "computer_access")["structuredContent"]
                if not grant["computer_access"] or grant["remembered"] or grant["targets"]:
                    raise RuntimeError("Expected a fresh, nonpersistent Computer Access grant")
                started = time.monotonic()
                with desktop_watch(fixtures, report) as check:
                    def checked_request(name, **arguments):
                        check()
                        return request(name, **arguments)

                    trial(checked_request, grant, fixtures, report, output)
                report["active_duration_seconds"] = round(time.monotonic() - started, 3)
        report["passed"] = True
        report["stage"] = "complete"
    except (RuntimeError, OSError, ValueError, TimeoutError) as error:
        report["failure"] = error.detail if isinstance(error, ToolRefused) else str(error)
    finally:
        (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report), flush=True)
        print(output, flush=True)
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
