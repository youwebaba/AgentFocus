"""Fixed, local integration test for Blender's cooperative data API."""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import zlib


ROOT = Path(__file__).resolve().parent
WORKER = ROOT / "blender" / "disposable_scene.py"
HOUSE_WORKER = ROOT / "blender" / "house_scene.py"


def blender_path(explicit=None):
    alias = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WindowsApps" / "blender-launcher.exe"
    if explicit is None:
        if alias.is_file():
            return alias  # Resolving an app execution alias changes its launch semantics.
        found = shutil.which("blender.exe")
        if found:
            return Path(found)
        raise RuntimeError("Blender was not found. Supply the absolute path with --blender.")
    if Path(explicit) == alias and alias.is_file():
        return alias
    candidate = Path(explicit).resolve(strict=True)
    if candidate.name.lower() not in {"blender.exe", "blender-launcher.exe"} or not candidate.is_file():
        raise RuntimeError("The selected executable must be blender.exe or blender-launcher.exe")
    return candidate


def run_demo(*, confirmed, executable=None, timeout=90):
    if confirmed is not True:
        raise ValueError("Explicit confirmation for a disposable Blender scene is required")
    executable = blender_path(executable)
    nonce = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="agentfocus-blender-") as directory:
        profile = Path(directory)
        result_path = profile / "result.json"
        with launch(executable, profile, WORKER, [str(result_path), nonce]) as (process, log_path):
            deadline = time.monotonic() + timeout
            state = read_result(process, log_path, result_path, deadline)
            verify(state, nonce)
            wait_for_launch(process, deadline)
            return state["state"]


@contextmanager
def launch(executable, profile, worker, arguments):
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("BLENDER_", "PYTHON"))
    }
    for key in ("CONFIG", "SCRIPTS", "DATAFILES", "EXTENSIONS"):
        path = profile / key.lower()
        path.mkdir()
        env[f"BLENDER_USER_{key}"] = str(path)
    command = [
        str(executable), "--background", "--factory-startup", "--disable-autoexec",
        "--offline-mode", "--python-exit-code", "17", "--python", str(worker),
        "--", *arguments,
    ]
    log_path = profile / "stdout.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command, cwd=profile, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            yield process, log_path
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def read_result(process, log_path, path, deadline, *, on_poll=None):
    while True:
        if on_poll is not None:
            on_poll()
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        status = process.poll()
        # The Store launcher can exit before its child publishes the result.
        if status:
            details = log_path.read_text(errors="replace")
            raise RuntimeError(f"Blender exited with status {status}.\n{details[-2000:]}")
        if time.monotonic() >= deadline:
            raise RuntimeError("No verified result arrived from the disposable Blender worker")
        time.sleep(0.02 if on_poll is not None else 0.15)


def wait_for_launch(process, deadline):
    status = process.wait(timeout=max(1, deadline - time.monotonic()))
    if status:
        raise RuntimeError(f"Blender launch process returned status {status}")


class HouseObservation:
    """Count activity and correlate process IDs in memory for this test only."""

    def __init__(self):
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.controlled_pids = set()
        self.foreground_pids = set()
        self.transitions = Counter()
        self.visible = False
        self.motion = False
        self.input_activity = False
        self.samples = 0
        self.error = None

    def sample(self):
        from af_windows import C, ENUM, Refused, W, cursor, foreground, u, window_owner

        class LastInput(C.Structure):
            _fields_ = [("size", W.UINT), ("tick", W.DWORD)]

        last_input = LastInput(C.sizeof(LastInput), 0)

        @ENUM
        def inspect(hwnd, _):
            try:
                pid = window_owner(hwnd)[1]
                if pid in self.controlled_pids and u.IsWindowVisible(hwnd):
                    self.visible = True
            except Refused:
                pass
            return True

        previous_pid = previous_cursor = previous_tick = None
        while True:
            _, pid = foreground()
            position = cursor()
            if not u.GetLastInputInfo(C.byref(last_input)):
                raise OSError("Windows input activity telemetry was unavailable")
            if pid is not None:
                self.foreground_pids.add(pid)
            if previous_pid is not None and pid is not None and pid != previous_pid:
                self.transitions[previous_pid, pid] += 1
            self.motion |= previous_cursor is not None and position != previous_cursor
            self.input_activity |= previous_tick is not None and last_input.tick != previous_tick
            previous_pid, previous_cursor, previous_tick = pid, position, last_input.tick
            if self.controlled_pids and not u.EnumWindows(inspect, 0):
                raise OSError("Windows visible window enumeration was unavailable")
            self.samples += 1
            self.ready.set()
            if self.stop.wait(0.015):
                return

    def observe(self):
        try:
            self.sample()
        except Exception as error:
            self.error = error
            self.ready.set()

    def __enter__(self):
        self.thread = threading.Thread(target=self.observe, daemon=True)
        self.thread.start()
        if not self.ready.wait(5) or self.error is not None:
            self.__exit__(None, None, None)
            raise RuntimeError("Windows activity observation could not start")
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()

    def summary(self):
        if self.error is not None:
            raise RuntimeError("Windows activity observation did not complete") from self.error
        if self.controlled_pids & self.foreground_pids or self.visible:
            raise RuntimeError("A controlled Blender process appeared in the foreground or had a visible window")
        return {
            "foreground_samples": self.samples,
            "blender_foreground_observed": False,
            "visible_blender_window_observed": False,
            "input_activity_observed": self.input_activity,
            "cursor_motion_observed": self.motion,
            "unrelated_foreground_transitions": sum(
                count for pair, count in self.transitions.items() if self.controlled_pids.isdisjoint(pair)
            ),
        }


def worker_pid(pid):
    return type(pid) is int and 0 < pid <= 0xFFFFFFFF


def verify_house(result, nonce, mode, pid):
    if not isinstance(result, dict) or result.get("nonce") != nonce:
        raise RuntimeError("Blender result does not belong to this launch")
    state = result.get("state")
    if (
        not isinstance(state, dict) or not worker_pid(pid) or not worker_pid(state.get("pid"))
        or state["pid"] != pid or state.get("mode") != mode
        or state.get("background") is not True or state.get("offline") is not True
        or state.get("verified") is not True
        or not isinstance(state.get("version"), str)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", state["version"])
    ):
        raise RuntimeError("Blender house result has invalid launch or verification state")
    meshes = [
        {
            "name": "Cube",
            "bounds": {"min": [-1, -1, 0], "max": [1, 1, 2]},
            "vertices": 8,
            "faces": 6,
            "face_sizes": [4] * 6,
        },
        {
            "name": "Pyramid",
            "bounds": {"min": [-1.16, -1.16, 2], "max": [1.16, 1.16, 3.16]},
            "vertices": 5,
            "faces": 5,
            "face_sizes": [3, 3, 3, 3, 4],
        },
    ]
    if state.get("meshes") != meshes or state.get("preview_dimensions") != [960, 960]:
        raise RuntimeError("Blender house scene does not match the expected geometry or preview dimensions")
    return state


def observe_start(path, nonce, mode, observation):
    marker = path.with_suffix(".started.json")
    if not marker.is_file():
        return None
    started = json.loads(marker.read_text(encoding="utf-8"))
    if (
        not isinstance(started, dict) or started.get("nonce") != nonce
        or started.get("phase") != mode or not worker_pid(started.get("pid"))
    ):
        raise RuntimeError("Blender startup marker did not match this launch")
    pid = started["pid"]
    observation.controlled_pids.add(pid)
    return pid


def run_house_phase(executable, profile, result_path, mode, observation, timeout):
    marker = result_path.with_suffix(".started.json")
    if result_path.exists() or marker.exists():
        raise RuntimeError("Blender handshake files must be new for each launch")
    nonce = secrets.token_hex(16)
    with launch(
        executable, profile, HOUSE_WORKER, [str(result_path), nonce, mode]
    ) as (process, log_path):
        observation.controlled_pids.add(process.pid)
        deadline = time.monotonic() + timeout
        pid = None

        def poll_start():
            nonlocal pid
            if pid is None:
                pid = observe_start(result_path, nonce, mode, observation)

        result = read_result(process, log_path, result_path, deadline, on_poll=poll_start)
        poll_start()
        state = verify_house(result, nonce, mode, pid)
        wait_for_launch(process, deadline)
    marker.unlink()
    result_path.unlink()
    return state


def validate_png(path, dimensions):
    size = path.stat().st_size
    if not 45 < size <= 32 * 1024 * 1024:
        raise RuntimeError("Blender PNG has an invalid file size")
    row_size = dimensions[0] * 3 + 1
    expected_size = row_size * dimensions[1]
    decoder = zlib.decompressobj()
    rows = bytearray()
    with path.open("rb") as source:
        if source.read(8) != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError("Blender preview is not a PNG")
        has_header = has_data = False
        while chunk := source.read(8):
            if len(chunk) != 8:
                break
            length, kind = struct.unpack(">I4s", chunk)
            if length > size:
                break
            data = source.read(length)
            checksum = source.read(4)
            if len(data) != length or checksum != struct.pack(">I", zlib.crc32(kind + data)):
                break
            if not has_header:
                if (
                    kind != b"IHDR" or length != 13
                    or list(struct.unpack(">II", data[:8])) != dimensions
                    or data[8:] != bytes((8, 2, 0, 0, 0))
                ):
                    break
                has_header = True
            elif kind == b"IDAT":
                has_data |= bool(data)
                try:
                    rows.extend(decoder.decompress(data, expected_size + 1 - len(rows)))
                except zlib.error as error:
                    raise RuntimeError("Blender PNG has invalid image data") from error
                if len(rows) > expected_size or decoder.unused_data:
                    break
            elif kind == b"IEND" and length == 0 and has_data and not source.read(1):
                if decoder.eof and len(rows) == expected_size and all(row <= 4 for row in rows[::row_size]):
                    return
                break
    raise RuntimeError("Blender PNG has invalid chunks or dimensions")


def house_artifacts(directory, dimensions):
    scene = directory / "House.blend"
    preview = directory / "House.png"
    with scene.open("rb") as source:
        if scene.stat().st_size < 1024 or source.read(7) != b"BLENDER":
            raise RuntimeError("Blender scene file has an invalid header or size")
    validate_png(preview, dimensions)
    checksums = {}
    for path in (scene, preview):
        with path.open("rb") as source:
            checksums[path.name] = hashlib.file_digest(source, "sha256").hexdigest()
    return checksums


def run_house(*, confirmed, executable=None, timeout=120):
    if confirmed is not True:
        raise ValueError("Explicit confirmation with --build-house is required")
    executable = blender_path(executable)
    with tempfile.TemporaryDirectory(prefix="agentfocus-house-") as directory:
        private = Path(directory)
        result_path = private / "result.json"
        with HouseObservation() as observation:
            build_profile, verify_profile = private / "build", private / "verify"
            build_profile.mkdir()
            verify_profile.mkdir()
            built = run_house_phase(executable, build_profile, result_path, "build", observation, timeout)
            digests = house_artifacts(private, built["preview_dimensions"])
            verified = run_house_phase(executable, verify_profile, result_path, "verify", observation, timeout)
            if any(built[field] != verified[field] for field in ("meshes", "preview_dimensions", "version")):
                raise RuntimeError("The reopened house differs from the built scene")
            if house_artifacts(private, verified["preview_dimensions"]) != digests:
                raise RuntimeError("Opening the saved house changed its files")
        activity = observation.summary()
        evidence = {
            "version": verified["version"],
            "background": verified["background"],
            "offline": verified["offline"],
            "verified_reopen": True,
            "meshes": verified["meshes"],
            "preview_dimensions": verified["preview_dimensions"],
            "sha256": digests,
            "observation": activity,
        }
        outputs = ROOT / "output"
        outputs.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output = Path(tempfile.mkdtemp(prefix=f"house-{stamp}-", dir=outputs))
        for name in digests:
            with (private / name).open("rb") as source, (output / name).open("xb") as target:
                shutil.copyfileobj(source, target)
        with (output / "run.json").open("x", encoding="utf-8") as target:
            json.dump(evidence, target, indent=2)
            target.write("\n")
        return output, evidence


def verify(result, nonce):
    if not isinstance(result, dict) or result.get("nonce") != nonce:
        raise RuntimeError("Blender result does not belong to this launch")
    state = result.get("state")
    if not isinstance(state, dict):
        raise RuntimeError("Blender result has no scene state")
    before, selected, after = (state.get(key) for key in ("initial", "selected", "after"))
    version = state.get("version")
    if not all(isinstance(item, dict) for item in (before, selected, after)) or not isinstance(version, str):
        raise RuntimeError("Blender result contains malformed scene state")
    new_light = "AgentFocus Light " + nonce
    initial_names = ["Camera", "Cube", "Light"]
    if (
        state.get("background") is not True or state.get("unsaved") is not True
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        or before.get("objects") != initial_names
        or before.get("lights") != ["Light"]
        or before.get("light_types") != {"Light": "POINT"}
        or selected.get("active") != "Light" or selected.get("selected") != ["Light"]
        or selected.get("objects") != initial_names
        or selected.get("light_types") != before["light_types"]
        or after.get("objects") != sorted([*initial_names, new_light])
        or after.get("lights") != [new_light, "Light"]
        or after.get("light_types") != {"Light": "POINT", new_light: "POINT"}
        or after.get("active") != new_light or after.get("selected") != [new_light]
        or state.get("rejected_invalid") is not True
        or state.get("rejected_duplicate") is not True
    ):
        raise RuntimeError("Blender scene readback did not match the requested disposable actions")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--confirm-disposable", action="store_true", help="Confirm running against a new unsaved factory scene")
    modes.add_argument("--build-house", action="store_true", help="Build and verify a new house scene in background Blender")
    parser.add_argument("--blender", help="Path to the Blender executable if discovery fails")
    args = parser.parse_args()
    try:
        if args.build_house:
            output, state = run_house(confirmed=True, executable=args.blender)
            state = {"output": str(output), **state}
        else:
            state = run_demo(confirmed=args.confirm_disposable, executable=args.blender)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
