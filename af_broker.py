"""Scoped background window operations and short-lived observation tokens."""

import base64
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import time

from af_windows import (
    BROKER_ROOT, Event, ForegroundWatch, Refused, UnknownOutcome, cursor, dimensions, foreground,
    geometry, identity, title, windows,
)


BIN = BROKER_ROOT / "bin"
SCOPES = {"inspect": 0, "capture": 1, "control": 2, "visual_control": 2}
VISUAL_ACTIONS = ("click", "drag", "type")
ATTACH_SECONDS = 300
CONSENT_SECONDS = 60
FRAME_SECONDS = 30
SAMPLE_SECONDS = 0.02
FOREGROUND_SETTLE_SECONDS = 0.25


def launch(exe, *arguments, stdin=subprocess.PIPE):
    return subprocess.Popen(
        [str(BIN / exe), *arguments], stdin=stdin, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
        encoding="utf-8", errors="strict",
    )


class Consent:
    def __init__(self, target, scope, guard):
        self.decision = None
        self.process = launch("Consent.exe")
        body = dict(
            hwnd=target.hwnd, pid=target.pid, created=target.created,
            app=target.exe, title=title(target.hwnd), scope=scope, guard=guard.name,
            parent=os.getpid(),
        )
        try:
            self.process.stdin.write(json.dumps(body) + "\n")
            self.process.stdin.close()
            threading.Thread(target=self._read_decision, daemon=True).start()
        except Exception:
            self.close()
            raise

    def _read_decision(self):
        try:
            self.decision = self.process.stdout.readline(32).strip() or "DENY"
        except (OSError, UnicodeError):
            self.decision = "DENY"

    def revoked(self):
        return self.process.poll() is not None

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=2)
        finally:
            for stream in (self.process.stdout, self.process.stderr, self.process.stdin):
                if stream and not stream.closed:
                    stream.close()


@dataclass
class Attachment:
    target: object
    scope: str
    guard: Event
    exclusive: Event
    consent: object = None
    adapter: object = None
    ready: bool = False
    until: float = 0
    watch: object = None
    unknown_since: float | None = None
    visual_click: tuple | None = None
    pointer_delivery: str = "synchronous"


@dataclass
class Frame:
    token: str
    attachment: Attachment
    shape: tuple
    size: tuple
    offset: tuple
    state: object
    expires: float
    backend: str
    image_digest: bytes | None
    visual_pixels: bytes | None = None
    visual_geometry: object = None
    visual_click: tuple | None = None


@dataclass
class Telemetry:
    before: tuple
    last: tuple
    cursor_before: tuple
    cursor_last: tuple
    cursor_samples: int = 1
    cursor_moved: bool = False
    foreground_changed: bool = False
    unrelated_switches: int = 0
    previous_known: tuple | None = None
    target_foreground_observed: bool = False
    guard_revoked: bool = False

    @classmethod
    def start(cls, target_pid):
        point = cursor()
        current = foreground()
        return cls(current, current, point, point, previous_known=current if all(current) else None,
                   target_foreground_observed=target_pid is not None and current[1] == target_pid)

    def sample(self, current, target_pid):
        point = cursor()
        self.cursor_samples += 1
        self.cursor_moved |= point != self.cursor_last
        self.cursor_last = point
        self.last = current
        self.target_foreground_observed |= current[1] == target_pid
        if all(current):
            self.foreground_changed |= current != self.before
            if self.previous_known and self.previous_known[1] != current[1] and current[1] != target_pid:
                self.unrelated_switches += 1
            self.previous_known = current

    def report(self):
        return {
            "foreground_before": self.before[0], "foreground_after": self.last[0],
            "focus_unchanged": not self.foreground_changed,
            "cursor_before": self.cursor_before, "cursor_after": self.cursor_last,
            "cursor_samples": self.cursor_samples, "cursor_motion_observed": self.cursor_moved,
            "unrelated_foreground_switches": self.unrelated_switches,
            "target_foreground_observed": self.target_foreground_observed,
            "guard_revoked": self.guard_revoked,
        }


class Broker:
    def __init__(self, consent_factory=Consent, *, authorization=None):
        self.consent_factory = consent_factory
        self.authorization = authorization
        self.attachment = None
        self.frame = None
        self.reason = "No attachment"
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.operation = None
        self.retired = None
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()

    def _monitor(self):
        while not self.stopped.wait(SAMPLE_SECONDS):
            with self.lock:
                if self.attachment:
                    try:
                        self._check(self.attachment)
                    except Exception:
                        if self.attachment:
                            self._detach("Background safety monitor failed")

    def _detach(self, reason):
        with self.lock:
            attached = self.attachment
            self.attachment = self.frame = None
            self.reason = reason
            if attached is None:
                return
            attached.guard.signal()
            if self.operation:
                self.operation.guard_revoked = True
            try:
                if attached.watch:
                    attached.watch.close()
                if attached.consent:
                    attached.consent.close()
            finally:
                if self.authorization:
                    claimed = (
                        reason == "Target process entered the foreground"
                        or foreground()[1] == attached.target.pid
                        or (attached.watch is not None and attached.watch.activated.is_set())
                    )
                    self.authorization.release(attached.guard, attached.target.pid, claimed)
                attached.guard.close()
                if self.operation:
                    self.retired = attached.exclusive
                else:
                    attached.exclusive.close()

    def close(self):
        self.stopped.set()
        self._detach("Client disconnected")

    def _check(self, attached):
        with self.lock:
            if self.attachment is not attached:
                raise Refused(self.reason)
            current = foreground()
            reason = None
            try:
                if self.operation:
                    self.operation.sample(current, attached.target.pid)
                target_active = current[1] == attached.target.pid or (
                    attached.watch is not None and attached.watch.activated.is_set()
                )
                guard_revoked = attached.guard.revoked()
                if self.operation:
                    self.operation.target_foreground_observed |= target_active
                    self.operation.guard_revoked |= guard_revoked
                    target_active = self.operation.target_foreground_observed
                now = time.monotonic()
                if not all(current):
                    if attached.unknown_since is None:
                        attached.unknown_since = now
                else:
                    attached.unknown_since = None
                if self.stopped.is_set():
                    reason = "Client disconnected"
                elif target_active:
                    reason = "Target process entered the foreground"
                elif self.authorization and self.authorization.revoked():
                    reason = "Computer Access was revoked or closed"
                elif not attached.ready and attached.consent and attached.consent.decision == "DENY":
                    reason = "Consent was declined"
                elif guard_revoked or (attached.consent and attached.consent.revoked()):
                    reason = "Consent was revoked or closed"
                elif attached.unknown_since is not None and now - attached.unknown_since >= FOREGROUND_SETTLE_SECONDS:
                    reason = "Foreground window ownership stayed unavailable"
                elif time.monotonic() > attached.until:
                    reason = "Attachment expired" if attached.ready else "Consent expired"
                elif identity(attached.target.hwnd, attached.target.pid) != attached.target:
                    reason = "Target window identity changed"
            except Refused as error:
                reason = str(error)
            if reason:
                self._detach(reason)
                raise Refused(reason)
            return all(current)

    def _before_dispatch(self, attached):
        while not self._check(attached):
            self.stopped.wait(SAMPLE_SECONDS)

    def _require(self, scope):
        with self.lock:
            attached = self.attachment
            if attached is None or not attached.ready:
                raise Refused("An approved attachment is required")
            self._check(attached)
            if SCOPES[scope] > SCOPES[attached.scope]:
                raise Refused("Attachment scope does not permit this operation")
            return attached

    def discover(self, **filters):
        return {"windows": windows(**filters)}

    def attach(self, hwnd, pid, scope, pointer_delivery="synchronous"):
        if pointer_delivery not in ("synchronous", "queued", "imgui_win32"):
            raise Refused("Unknown pointer delivery mode")
        if pointer_delivery != "synchronous" and scope != "visual_control":
            raise Refused("This pointer delivery mode requires the visual_control scope")
        with self.lock:
            if self.stopped.is_set():
                raise Refused("Client disconnected")
            if self.attachment:
                raise Refused("Detach the current attachment before requesting permission")
            target = identity(hwnd, pid)
            if self.authorization:
                self.authorization.check_target(target)
            _, foreground_pid = foreground()
            if foreground_pid == pid:
                raise Refused("Move the target process to the background before requesting attachment")
            geometry(hwnd)
            exclusive = Event(f"Local\\AgentFocus.Target.{pid}.{target.created}.{hwnd}")
            try:
                guard = Event("Local\\AgentFocus.Guard." + secrets.token_hex(24))
            except Exception:
                exclusive.close()
                raise
            until = float("inf") if self.authorization else time.monotonic() + CONSENT_SECONDS
            attached = Attachment(target, scope, guard, exclusive, until=until,
                                  pointer_delivery=pointer_delivery)
            self.attachment = attached
        try:
            with self.lock:
                if self.authorization:
                    self.authorization.register(guard, pid)
                self._check(attached)
                attached.watch = ForegroundWatch(pid, guard)
            self._before_dispatch(attached)
            with self.lock:
                self._check(attached)
                if self.authorization:
                    return self._approve(attached)
                try:
                    consent_scope = {"queued": "visual_queued", "imgui_win32": "visual_imgui"}.get(
                        pointer_delivery, scope
                    )
                    attached.consent = self.consent_factory(target, consent_scope, guard)
                except Exception:
                    raise Refused("Unable to show Windows consent") from None
            while True:
                with self.lock:
                    self._check(attached)
                    decision = attached.consent.decision
                    if decision == "ALLOW":
                        return self._approve(attached)
                    if decision is not None:
                        raise Refused("Consent was declined")
                self.stopped.wait(SAMPLE_SECONDS)
        except Exception as error:
            if self.attachment is attached:
                self._detach(str(error))
            raise

    def _approve(self, attached):
        if attached.scope != "visual_control":
            from af_canvas import bind

            attached.adapter = bind(attached.target)
        self._check(attached)
        attached.ready = True
        if self.authorization is None:
            attached.until = time.monotonic() + ATTACH_SECONDS
        return self.status()

    def computer_target(self):
        with self.lock:
            attached = self.attachment
            if not attached or not attached.ready:
                return None
            target = attached.target
            return {"app": Path(target.exe).name, "pid": target.pid, "hwnd": target.hwnd,
                    "guard": attached.guard.name}

    def detach(self):
        self._detach("Client detached")
        return self.status()

    def status(self):
        with self.lock:
            attached = self.attachment
            if attached:
                try:
                    self._check(attached)
                except Refused:
                    attached = None
            if not attached:
                return {"attached": False, "reason": self.reason}
            target = attached.target
            actions = ["click", "type", "double_click", "drag", "scroll"] if attached.adapter else ["click", "type"]
            visual = attached.scope == "visual_control"
            return {
                "attached": attached.ready, "pending": not attached.ready, "scope": attached.scope,
                "hwnd": target.hwnd, "pid": target.pid, "executable": Path(target.exe).name,
                "backend": "window_messages" if visual else ("canvas_fixture" if attached.adapter else "native"),
                **({"pointer_delivery": attached.pointer_delivery} if visual else {}),
                "mutation_actions": list(VISUAL_ACTIONS) if visual else actions if attached.scope == "control" else [],
                "expires_in_seconds": None if self.authorization else max(0, int(attached.until - time.monotonic())),
            }

    def _run(self, attached, exe, arguments=(), body=None, mutation=False):
        self._before_dispatch(attached)
        try:
            process = launch(exe, *arguments)
        except OSError:
            raise Refused(f"{exe} could not be started. Build the native helpers first.") from None
        try:
            deadline = time.monotonic() + 12
            while True:
                try:
                    out, err = process.communicate(body, timeout=SAMPLE_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    body = None
                    self._check(attached)
                    if time.monotonic() >= deadline:
                        raise Refused(f"{exe} timed out")
            self._before_dispatch(attached)
        except Exception as error:
            if mutation:
                raise UnknownOutcome(str(error)) from error
            raise
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if process.returncode:
            message = err.strip()[:1000] or f"{exe} failed"
            if mutation and (message.startswith("Outcome unknown:") or not err.strip() or process.returncode != 1):
                raise UnknownOutcome(message)
            raise Refused(message)
        return out

    def _native(self, attached, shape, action, mutation=False, **args):
        width, height, dpi = shape
        body = json.dumps({
            "action": action, "hwnd": attached.target.hwnd, "pid": attached.target.pid,
            "created": attached.target.created, "guard": attached.guard.name,
            "width": width, "height": height, "dpi": dpi, **args,
        }) + "\n"
        out = self._run(attached, "AgentFocusNative.exe", body=body, mutation=mutation)
        try:
            result = json.loads(out)
            if not isinstance(result["result"], dict):
                raise ValueError("Invalid native operation response")
            return result["result"]
        except (TypeError, KeyError, ValueError):
            if mutation:
                raise UnknownOutcome("Native mutation returned an invalid response") from None
            raise Refused("Invalid native operation response") from None

    def _state(self, attached, shape):
        if attached.adapter:
            try:
                state = attached.adapter.snapshot()
            except RuntimeError as error:
                raise Refused(str(error)) from error
            self._check(attached)
            return state, state
        result = self._native(attached, shape, "inspect")
        if (result.get("width"), result.get("height")) != shape[:2]:
            raise Refused("Window size changed during inspect")
        controls = result.get("controls")
        if not isinstance(controls, list):
            raise Refused("Native inspect did not return a control list")
        state = {"controls": controls, "truncated": result.get("truncated"),
                 "sensitive": result.get("sensitive_controls_detected")}
        return result, state

    def _wgc(self, attached, geo, encode=True):
        from PIL import Image

        extended = geo.extended
        if extended is None:
            raise Refused("DWM visible frame bounds are unavailable")
        size = dimensions(extended)
        offset = extended[0] - geo.outer[0], extended[1] - geo.outer[1]
        if min(offset) < 0 or min(size) <= 0 or any(
            start + length > outer for start, length, outer in zip(offset, size, geo.shape[:2])
        ):
            raise Refused("DWM frame cannot be mapped into the outer window")
        with tempfile.TemporaryDirectory(prefix="AgentFocus-") as directory:
            bmp = Path(directory) / "frame.bmp"
            self._run(attached, "CaptureWgc.exe", (
                str(attached.target.hwnd), str(attached.target.pid), str(bmp),
                str(attached.target.created), attached.guard.name,
            ))
            with Image.open(bmp, formats=["BMP"]) as image:
                if image.size != size:
                    raise Refused("Captured dimensions do not match DWM frame bounds")
                rgb = image.convert("RGB")
                if all(low == high for low, high in rgb.getextrema()):
                    raise Refused("Capture returned a uniform frame")
                pixels = rgb.tobytes()
                fingerprint = pixels if attached.scope == "visual_control" else hashlib.sha256(pixels).digest()
                value = None
                if encode:
                    png = io.BytesIO()
                    rgb.save(png, format="PNG")
                    value = base64.b64encode(png.getvalue()).decode("ascii")
        return value, size, offset, fingerprint

    def _printwindow(self, attached, geo):
        from PIL import Image

        result = self._native(attached, geo.shape, "screenshot")
        value = result["image"]
        with Image.open(io.BytesIO(base64.b64decode(value, validate=True)), formats=["PNG"]) as image:
            if image.size != geo.shape[:2]:
                raise Refused("PrintWindow dimensions do not match outer frame bounds")
            rgb = image.convert("RGB")
            if all(low == high for low, high in rgb.getextrema()):
                raise Refused("PrintWindow returned a uniform frame")
            digest = hashlib.sha256(rgb.tobytes()).digest()
        return value, geo.shape[:2], (0, 0), digest

    def _unchanged(self, attached, geo):
        self._check(attached)
        if geometry(attached.target.hwnd) != geo:
            attached.visual_click = None
            raise Refused("Window geometry changed during observation")

    def observe(self, capture=None):
        attached = self._require("capture" if capture else "inspect")
        with self.lock:
            self.frame = None
            click = attached.visual_click
            attached.visual_click = None
        visual = attached.scope == "visual_control"
        if visual and capture not in (None, "wgc"):
            raise Refused("Visual control requires Windows Graphics Capture")
        geo = geometry(attached.target.hwnd)
        info, state = self._state(attached, geo.shape)
        image = digest = None
        size, offset = geo.shape[:2], (0, 0)
        if capture:
            if state.get("sensitive"):
                raise Refused("Capture refused because sensitive native controls were detected")
            if state.get("truncated"):
                raise Refused("Capture refused because the native control tree could not be fully checked")
            self._unchanged(attached, geo)
            if capture == "wgc":
                image, size, offset, digest = self._wgc(attached, geo)
            else:
                image, size, offset, digest = self._printwindow(attached, geo)
            _, current = self._state(attached, geo.shape)
            if state != current:
                raise Refused("Window state changed during capture")
        self._unchanged(attached, geo)
        with self.lock:
            self._check(attached)
            token = secrets.token_urlsafe(24)
            # Only this screenshot can authorize typing. The caller must inspect it
            # and confirm the intended editor visibly has focus before sending text.
            visual_click = None
            if visual and capture == "wgc" and click and click[1] == geo and click[2] >= time.monotonic():
                visual_click = click[0], click[2]
            self.frame = Frame(token, attached, geo.shape, size, offset, state,
                               time.monotonic() + FRAME_SECONDS, capture or "inspect",
                               None if visual else digest, digest if visual else None,
                               geo if visual else None, visual_click)
        result = {
            "frame": token, "frame_expires_in_seconds": FRAME_SECONDS,
            "geometry": {
                "width": size[0], "height": size[1], "dpi": geo.dpi,
                "outer_width": geo.shape[0], "outer_height": geo.shape[1],
                "outer_offset_x": offset[0], "outer_offset_y": offset[1],
                "origin": "dwm_extended_frame" if capture == "wgc" else "outer_window",
            },
            "backend": capture or ("canvas_fixture" if attached.adapter else "native"),
        }
        if capture:
            result["image"] = image
        else:
            result["state"] = info
        return result

    def _check_visual_frame(self, attached, frame, geo, action, args, points):
        from PIL import Image, ImageChops

        if action == "type":
            if "id" in args or not 1 <= len(args["text"]) <= 128 or any(
                not " " <= char <= "~" for char in args["text"]
            ):
                raise Refused("Visual typing requires 1 to 128 printable ASCII characters and no control ID")
            if frame.visual_click is None or frame.visual_click[1] < time.monotonic():
                raise Refused("Visual typing requires the first WGC screenshot after a preceding visual click")
            points = [frame.visual_click[0]]
        elif action == "drag":
            (start_x, start_y), (end_x, end_y) = points
            dx, dy = end_x - start_x, end_y - start_y
            # Keep the 16-pixel patches overlapping along the WGC drag path.
            intervals = max(1, (max(abs(dx), abs(dy)) + 15) // 16)
            points = [(start_x + round(dx * step / intervals), start_y + round(dy * step / intervals))
                      for step in range(intervals + 1)]

        _, size, offset, pixels = self._wgc(attached, geo, encode=False)
        if size != frame.size or offset != frame.offset:
            raise Refused("WGC capture geometry changed")
        before = Image.frombytes("RGB", size, frame.visual_pixels)
        after = Image.frombytes("RGB", size, pixels)
        red, green, blue = ImageChops.difference(before, after).split()
        changed = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        for x, y in points:
            patch = changed.crop((max(0, x - 16), max(0, y - 16),
                                  min(size[0], x + 17), min(size[1], y + 17)))
            bounds = patch.getbbox()
            if bounds is None:
                continue
            left, top, right, bottom = bounds
            if action != "type" or right - left > 3 or bottom - top > 24:
                raise Refused("Captured pixels changed at the input location. Observe again.")
        unchanged = changed.histogram()[0]
        total = size[0] * size[1]
        if (total - unchanged) * 200 > total:
            raise Refused("Too many captured pixels changed. Observe the current window again.")
        _, current = self._state(attached, geo.shape)
        if current != frame.state:
            raise Refused("Window state changed during visual recheck. Observe again.")

    def mutate(self, action, token, **args):
        attached = self._require("control")
        visual = attached.scope == "visual_control"
        with self.lock:
            attached.visual_click = None
            frame = self.frame
            if frame is None or frame.attachment is not attached or not secrets.compare_digest(frame.token, token):
                if visual and frame is not None and frame.attachment is attached:
                    frame.visual_click = None
                raise Refused("Frame token is invalid, superseded, or consumed")
            self.frame = None
        if frame.expires < time.monotonic():
            raise Refused("Frame token expired")
        geo = geometry(attached.target.hwnd)
        if geo.shape != frame.shape:
            raise Refused("Window size or DPI changed. Observe the current window again.")
        if frame.backend == "wgc":
            extended = geo.extended
            if extended is None or dimensions(extended) != frame.size or (
                extended[0] - geo.outer[0], extended[1] - geo.outer[1]
            ) != frame.offset:
                raise Refused("DWM frame geometry changed")
        if visual and (frame.backend != "wgc" or frame.visual_pixels is None):
            raise Refused("Visual control mutations require a fresh WGC screenshot")
        if visual and geo != frame.visual_geometry:
            raise Refused("Window geometry changed. Observe the current window again.")
        if visual and action not in VISUAL_ACTIONS:
            raise Refused("Visual control only supports click, drag and type")
        if not visual and not attached.adapter and action not in {"click", "type"}:
            raise Refused("This action requires a compatible cooperative backend")
        points = []
        for x, y in (("x", "y"), ("end_x", "end_y")):
            if x in args:
                if not (0 <= args[x] < frame.size[0] and 0 <= args[y] < frame.size[1]):
                    raise Refused("Coordinate is outside the observed frame")
                points.append((args[x], args[y]))
                args[x] += frame.offset[0]
                args[y] += frame.offset[1]
        _, state = self._state(attached, geo.shape)
        comparable = state
        previous = frame.state
        if attached.adapter:
            comparable = {key: value for key, value in state.items() if key != "bounds"}
            previous = {key: value for key, value in frame.state.items() if key != "bounds"}
        if comparable != previous or state.get("truncated"):
            raise Refused("Window state changed or could not be fully observed. Observe again.")
        if visual:
            if state.get("sensitive"):
                raise Refused("Visual control refused because sensitive native controls were detected")
            self._check_visual_frame(attached, frame, geo, action, args, points)
        elif frame.image_digest is not None:
            if frame.backend == "wgc":
                _, _, _, digest = self._wgc(attached, geo, encode=False)
            else:
                _, _, _, digest = self._printwindow(attached, geo)
            if not secrets.compare_digest(frame.image_digest, digest):
                raise Refused("Captured pixels changed. Observe the current window again.")
        if frame.expires < time.monotonic():
            raise Refused("Frame token expired before dispatch")
        self._unchanged(attached, geo)
        self._before_dispatch(attached)
        try:
            if visual:
                from af_messages import dispatch_input

                click_deadline = frame.visual_click[1] if action == "type" else None

                def check():
                    self._before_dispatch(attached)
                    self._unchanged(attached, geo)
                    if frame.expires < time.monotonic():
                        raise Refused("Frame token expired before dispatch")
                    if click_deadline is not None and click_deadline < time.monotonic():
                        raise Refused("Preceding visual click expired before dispatch")

                if attached.pointer_delivery in ("queued", "imgui_win32") and action in ("click", "drag"):
                    def packet_guard():
                        # Keep this check small and synchronize with guard-handle closure.
                        with self.lock:
                            if (self.attachment is not attached or self.stopped.is_set()
                                    or not attached.ready or attached.guard.revoked()
                                    or (self.authorization and self.authorization.revoked())
                                    or (attached.watch is not None and attached.watch.activated.is_set())):
                                raise Refused("Queued pointer delivery was revoked")
                            if time.monotonic() > min(frame.expires, attached.until):
                                raise Refused("Queued pointer delivery expired")

                    options = {"packet_guard": packet_guard}
                    if attached.pointer_delivery == "imgui_win32" and action == "drag":
                        options["imgui_drag"] = True
                    result = dispatch_input(attached.target, geo, action, args, check, **options)
                else:
                    result = dispatch_input(attached.target, geo, action, args, check)
                if action == "click":
                    attached.visual_click = (points[0], geo, time.monotonic() + FRAME_SECONDS)
                result = {**result, "dispatched": True, "verified": False,
                          "verification": "Take a new WGC screenshot and verify the application result."}
            elif attached.adapter:
                if "id" in args:
                    raise Refused("Canvas fixture typing does not accept a native control ID")
                result = attached.adapter.mutate(action, args, state, attached.guard.name)
            elif action == "type":
                if "id" not in args:
                    raise Refused("Native typing requires an observed editable control ID")
                result = self._native(attached, geo.shape, "set_value", True, id=args["id"],
                                      value=args["text"], expected_controls=state["controls"])
            else:
                result = self._native(attached, geo.shape, "click_at", True, **args,
                                      expected_controls=state["controls"])
            try:
                self._before_dispatch(attached)
            except Refused as error:
                raise UnknownOutcome(str(error)) from error
            return result
        except Refused:
            raise
        except Exception as error:
            self._detach("Uncertain mutation outcome")
            message = str(error).removeprefix("Outcome unknown:").strip()
            raise UnknownOutcome(f"Outcome unknown. Attachment revoked. {message}") from error

    def dispatch(self, name, args):
        if name in {"discover", "attach", "status", "detach"}:
            return getattr(self, name)(**args)
        read_only = name in {"inspect", "screenshot"}
        with self.lock:
            initial = self.attachment
            self.operation = Telemetry.start(initial.target.pid if initial else None)
        try:
            if read_only:
                result = self.observe(args.get("backend", "wgc") if name == "screenshot" else None)
            else:
                result = self.mutate(name, args["frame"], **{key: value for key, value in args.items()
                                                             if key != "frame"})
            try:
                self._before_dispatch(initial)
            except Refused as error:
                if read_only:
                    raise
                raise UnknownOutcome(f"Outcome unknown. Attachment revoked. {error}") from error
            with self.lock:
                return {**result, "telemetry": self.operation.report()}
        finally:
            with self.lock:
                if self.retired:
                    self.retired.close()
                    self.retired = None
                self.operation = None
