"""Blender worker checks. The real operation requires an explicit test flag."""

import argparse
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from af_blender import HouseObservation, run_demo, run_house, validate_png, verify, verify_house


class BlenderAdapterChecks(unittest.TestCase):
    def test_requires_explicit_confirmation(self):
        with self.assertRaisesRegex(ValueError, "Explicit confirmation"):
            run_demo(confirmed=False)

    def test_rejects_missing_or_malformed_result(self):
        with self.assertRaisesRegex(RuntimeError, "belong"):
            verify({"nonce": "old"}, "current")
        with self.assertRaisesRegex(RuntimeError, "malformed"):
            verify({"nonce": "current", "state": {"initial": []}}, "current")

    def test_rejects_valid_envelope_without_expected_scene(self):
        initial = {"objects": ["Camera", "Cube", "Light"], "lights": ["Light"]}
        worker = {
            "nonce": "current",
            "state": {
                "initial": initial,
                "selected": initial,
                "after": initial,
                "background": True,
                "unsaved": True,
                "version": "5.0.1",
                "rejected_invalid": True,
                "rejected_duplicate": True,
            },
        }
        with self.assertRaisesRegex(RuntimeError, "readback"):
            verify(worker, "current")

    def test_house_requires_opt_in(self):
        with self.assertRaisesRegex(ValueError, "Explicit confirmation"):
            run_house(confirmed=False)

    def test_house_rejects_wrong_nonce_worker_or_geometry(self):
        result = {
            "nonce": "current",
            "state": {
                "pid": 321, "mode": "verify", "version": "5.0.1",
                "background": True, "offline": True, "verified": True,
                "preview_dimensions": [960, 960],
                "meshes": [
                    {
                        "name": "Cube", "vertices": 8, "faces": 6, "face_sizes": [4] * 6,
                        "bounds": {"min": [-1, -1, 0], "max": [1, 1, 2]},
                    },
                    {
                        "name": "Pyramid", "vertices": 5, "faces": 5, "face_sizes": [3, 3, 3, 3, 4],
                        "bounds": {"min": [-1.16, -1.16, 2], "max": [1.16, 1.16, 3.16]},
                    },
                ],
            },
        }
        self.assertIs(verify_house(result, "current", "verify", 321), result["state"])
        with self.assertRaisesRegex(RuntimeError, "belong"):
            verify_house(result, "older", "verify", 321)
        with self.assertRaisesRegex(RuntimeError, "verification state"):
            verify_house(result, "current", "verify", 345)
        result["state"]["meshes"][1]["faces"] = 4
        with self.assertRaisesRegex(RuntimeError, "geometry"):
            verify_house(result, "current", "verify", 321)

    def test_house_checks_preview_dimensions_and_image_data(self):
        def chunk(kind, payload):
            return (
                struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload))
            )

        header = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">II5B", 1, 1, 8, 2, 0, 0, 0))
        ending = chunk(b"IEND", b"")
        with tempfile.TemporaryDirectory() as directory:
            preview = Path(directory) / "House.png"
            preview.write_bytes(header + chunk(b"IDAT", zlib.compress(b"\x00\x00\xff\x00")) + ending)
            validate_png(preview, [1, 1])
            with self.assertRaisesRegex(RuntimeError, "dimensions"):
                validate_png(preview, [2, 1])
            preview.write_bytes(header + chunk(b"IDAT", b"invalid compressed pixels") + ending)
            with self.assertRaisesRegex(RuntimeError, "image data"):
                validate_png(preview, [1, 1])

    def test_house_fails_if_a_worker_was_foreground_before_its_pid_was_known(self):
        observation = HouseObservation()
        observation.foreground_pids.add(44)
        self.assertFalse(observation.summary()["blender_foreground_observed"])
        observation.controlled_pids.add(44)
        with self.assertRaisesRegex(RuntimeError, "foreground"):
            observation.summary()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-disposable", action="store_true")
    parser.add_argument("--blender")
    args = parser.parse_args()
    unit = unittest.main(argv=[sys.argv[0]], exit=False)
    if not unit.result.wasSuccessful():
        raise SystemExit(1)
    if args.run_disposable:
        state = run_demo(confirmed=True, executable=args.blender)
        evidence = Path(__file__).resolve().parents[1] / "evidence"
        evidence.mkdir(exist_ok=True)
        (evidence / "blender-disposable.json").write_text(
            json.dumps(state, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"Blender {state['version']}, background={state['background']}, unsaved={state['unsaved']}. "
            f"Selected {state['selected']['active']}, verified new active light, "
            "and rejected a non-light selection and a duplicate light with unchanged state."
        )
