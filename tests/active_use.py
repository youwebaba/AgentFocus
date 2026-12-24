"""Measure non-activating fixture operation during ordinary desktop use."""

import argparse
import json
import threading
import time

from af_windows import BROKER_ROOT, cursor, foreground
from tests.support import Client, Fixture, assert_background_stacking
from tests.test_native import named, point


def run(check_stacking=False):
    summary = dict(
        completed=False, native_label_verified=False, canvas_click_verified=False,
        canvas_text_verified=False, wgc_frames=0, unrelated_pid_switches=0,
        unrelated_switches_during_operations=0, cursor_motion_observed=False,
        attachments_remained_approved=False, successful_operations=0,
    )
    path = BROKER_ROOT / "evidence" / ("active-stacking-031.json" if check_stacking else "active-use.json")
    if check_stacking:
        summary.update(stacking_verified=False, stacking_observations=0,
                       stable_foreground_pairs=0, stacking_violation_observed=False,
                       switching_conclusive=False)
    started = time.monotonic()
    stop = threading.Event()

    def sample():
        previous_pid = None
        previous_foreground = None
        previous_cursor = cursor()
        while not stop.wait(0.02):
            current = foreground()
            _, pid = current
            if pid in target_pids:
                summary["target_foreground_observed"] = True
            elif pid:
                if previous_pid and previous_pid != pid:
                    summary["unrelated_pid_switches"] += 1
                previous_pid = pid
            if (check_stacking and not summary["stacking_violation_observed"]
                    and all(process.poll() is None for process in fixture_processes)):
                stable = current == previous_foreground and all(current) and pid not in target_pids
                try:
                    for hwnd in fixture_hwnds:
                        assert_background_stacking(hwnd, current if stable else None)
                        summary["stacking_observations"] += 1
                    if stable and current == foreground():
                        summary["stable_foreground_pairs"] += len(fixture_hwnds)
                except AssertionError:
                    summary["stacking_violation_observed"] = True
            previous_foreground = current
            position = cursor()
            summary["cursor_motion_observed"] |= position != previous_cursor
            previous_cursor = position

    stage = "fixture_setup"

    def call(client, name, **args):
        nonlocal stage
        target = "native" if client.fixture.exe.name == "Fixture.exe" else "canvas"
        stage = f"{target}_{name}"
        result = client.call(name, **args)
        telemetry = result["telemetry"]
        summary["successful_operations"] += 1
        summary["unrelated_switches_during_operations"] += telemetry["unrelated_foreground_switches"]
        if name == "screenshot":
            summary["wgc_frames"] += 1
        return result

    sample_thread = None
    summary["target_foreground_observed"] = False
    try:
        with Fixture() as native, Fixture("CanvasFixture.exe") as canvas, Client(native) as n, Client(canvas) as c:
            target_pids = {native.pid, canvas.pid}
            fixture_hwnds = (native.hwnd, canvas.hwnd)
            fixture_processes = (native.proc, canvas.proc)
            sample_thread = threading.Thread(target=sample, daemon=True)
            sample_thread.start()
            stage = "native_attach"
            n.attach()
            stage = "canvas_attach"
            c.attach()
            step = 0
            while True:
                text = f"Active-use verification {step}"
                observed = call(n, "inspect")
                edit = named(observed, "Fixture input")
                call(n, "type", id=edit["id"], text=text, frame=observed["frame"])
                observed = call(n, "inspect")
                call(n, "click", frame=observed["frame"], **point(named(observed, "Apply fixture")))
                named(call(n, "inspect"), f"Applied: {text}")
                summary["native_label_verified"] = True

                frame = call(c, "screenshot")
                geometry = frame["geometry"]
                result = call(c, "click", frame=frame["frame"],
                              x=315 - geometry["outer_offset_x"], y=73 - geometry["outer_offset_y"])
                assert result["verified"] and result["state"]["marker"] == [315, 73]
                summary["canvas_click_verified"] = True
                observed = call(c, "inspect")
                call(c, "type", frame=observed["frame"], text=text)
                assert call(c, "inspect")["state"]["text"] == text
                summary["canvas_text_verified"] = True
                stage = "attachment_status"
                assert n.call("status")["attached"] and c.call("status")["attached"]
                step += 1
                enough = (summary["unrelated_pid_switches"] >= 2 and
                          summary["unrelated_switches_during_operations"] >= 1 and
                          summary["cursor_motion_observed"])
                elapsed = time.monotonic() - started
                if (enough and (not check_stacking or elapsed >= 15)) or elapsed >= 25:
                    summary["attachments_remained_approved"] = True
                    summary["completed"] = enough and not summary["target_foreground_observed"]
                    if check_stacking:
                        summary["switching_conclusive"] = enough
                    break
    except Exception as error:
        summary["error_type"] = type(error).__name__
        summary["failed_stage"] = stage
    finally:
        stop.set()
        if sample_thread:
            sample_thread.join()
        if check_stacking:
            summary["stacking_verified"] = (
                summary["stable_foreground_pairs"] > 0
                and not summary["stacking_violation_observed"]
                and summary["attachments_remained_approved"]
                and time.monotonic() - started >= 15
            )
        summary["duration_seconds"] = round(time.monotonic() - started, 2)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary))
    return int(not summary["completed"] or (check_stacking and not summary["stacking_verified"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-stacking", action="store_true",
                        help="Also verify fixture window order and save separate stacking evidence")
    raise SystemExit(run(check_stacking=parser.parse_args().check_stacking))
