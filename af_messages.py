"""Dispatch a limited input sequence to one approved Win32 surface."""

import ctypes as C
from ctypes import wintypes as W
import time

from af_windows import ENUM, Refused, UnknownOutcome, api, u, window_owner


WM_NULL = 0x0000
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEWHEEL = 0x020A
MK_LBUTTON = 0x0001
SEND_FLAGS = 0x0001 | 0x0002 | 0x0020  # BLOCK, ABORTIFHUNG, ERRORONEXIT
SEND_TIMEOUT_MS = 150
PHASE_PAUSE = 0.055
DRAG_PAUSE = 0.020
DRAG_STEPS = 8
PER_MONITOR_V1 = C.c_void_p(-3)
PER_MONITOR_V2 = C.c_void_p(-4)
LEGACY_CONTEXTS = (C.c_void_p(-1), C.c_void_p(-2))

_enabled = api(u, "IsWindowEnabled", W.BOOL, W.HWND)
_enum_children = api(u, "EnumChildWindows", W.BOOL, W.HWND, ENUM, W.LPARAM)
_window_dpi_context = api(u, "GetWindowDpiAwarenessContext", W.HANDLE, W.HWND)
_client_rect = api(u, "GetClientRect", W.BOOL, W.HWND, C.POINTER(W.RECT))
_client_to_screen = api(u, "ClientToScreen", W.BOOL, W.HWND, C.POINTER(W.POINT))
_to_physical = api(u, "LogicalToPhysicalPointForPerMonitorDPI", W.BOOL,
                   W.HWND, C.POINTER(W.POINT))
_send_message = api(u, "SendMessageTimeoutW", W.LPARAM, W.HWND, W.UINT, W.WPARAM,
                    W.LPARAM, W.UINT, W.UINT, C.POINTER(C.c_size_t))
_post_message = api(u, "PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
_physical_cursor = api(u, "GetPhysicalCursorPos", W.BOOL, C.POINTER(W.POINT))
_window_at_physical_point = api(u, "WindowFromPhysicalPoint", W.HWND, W.POINT)


def _client_bounds(target, geo):
    hwnd = target.hwnd
    if (hwnd in (0, 0xFFFF) or window_owner(hwnd) != (target.thread, target.pid)
            or u.GetAncestor(hwnd, 2) != hwnd or not u.IsWindowVisible(hwnd)
            or u.IsIconic(hwnd) or not _enabled(hwnd)):
        raise Refused("Message input requires the approved enabled top-level window")

    has_visible_child = False

    @ENUM
    def check_child(child, _):
        nonlocal has_visible_child
        has_visible_child = bool(u.IsWindowVisible(child))
        return not has_visible_child

    _enum_children(hwnd, check_child, 0)
    if has_visible_child:
        raise Refused("Message input requires a single surface without visible child windows")

    context = _window_dpi_context(hwnd)
    same_context = u.AreDpiAwarenessContextsEqual
    if not context:
        raise Refused("Target DPI awareness is unavailable")
    per_monitor = any(same_context(context, mode) for mode in (PER_MONITOR_V1, PER_MONITOR_V2))
    if not per_monitor and not any(same_context(context, mode) for mode in LEGACY_CONTEXTS):
        raise Refused("Target DPI awareness is unsupported")

    physical = _measure_client(hwnd, geo, PER_MONITOR_V2)
    if not per_monitor and _measure_client(hwnd, geo, context, verify_one_to_one=True) != physical:
        raise Refused("Target client coordinates are DPI virtualized")
    return physical


def _measure_client(hwnd, geo, context, *, verify_one_to_one=False):
    previous = u.SetThreadDpiAwarenessContext(context)
    if not previous:
        raise Refused("Physical pixel coordinates are unavailable")
    try:
        if not u.AreDpiAwarenessContextsEqual(u.GetThreadDpiAwarenessContext(), context):
            raise Refused("Requested DPI context is unavailable")
        outer, client = W.RECT(), W.RECT()
        if (not u.GetWindowRect(hwnd, C.byref(outer)) or not _client_rect(hwnd, C.byref(client))
                or not geo.dpi or u.GetDpiForWindow(hwnd) != geo.dpi
                or (outer.left, outer.top, outer.right, outer.bottom) != geo.outer):
            raise Refused("Observed window bounds or DPI changed or are unavailable")
        origin = W.POINT(client.left, client.top)
        opposite = W.POINT(client.right, client.bottom)
        if (client.left != 0 or client.top != 0
                or not 0 < client.right <= 32768 or not 0 < client.bottom <= 32768
                or not _client_to_screen(hwnd, C.byref(origin))
                or not _client_to_screen(hwnd, C.byref(opposite))
                or not outer.left <= origin.x < opposite.x <= outer.right
                or not outer.top <= origin.y < opposite.y <= outer.bottom
                or opposite.x - origin.x != client.right
                or opposite.y - origin.y != client.bottom):
            raise Refused("Client bounds cannot be mapped to observed physical pixels")
        if verify_one_to_one:
            for point in (origin, opposite):
                logical = point.x, point.y
                if not _to_physical(hwnd, C.byref(point)) or (point.x, point.y) != logical:
                    raise Refused("Target client coordinates are DPI virtualized")
        return origin.x - outer.left, origin.y - outer.top, client.right, client.bottom
    finally:
        u.SetThreadDpiAwarenessContext(previous)


def _client_point(x, y, bounds):
    offset_x, offset_y, width, height = bounds
    if type(x) is not int or type(y) is not int:
        raise Refused("Coordinates must be integers")
    client_x, client_y = x - offset_x, y - offset_y
    if not (0 <= client_x < width and 0 <= client_y < height):
        raise Refused("Coordinate is outside the observed client area")
    return client_x, client_y


def _sequence(action, args, bounds):
    if action == "type":
        value = args["text"]
        if not isinstance(value, str) or not 1 <= len(value) <= 128 or any(
            not " " <= char <= "~" for char in value
        ):
            raise Refused("Message typing requires 1–128 printable ASCII characters")
        for char in value:
            yield WM_CHAR, ord(char), 1, 0
        return

    start_x, start_y = _client_point(args["x"], args["y"], bounds)
    end_x, end_y = start_x, start_y
    if action == "drag":
        end_x, end_y = _client_point(args["end_x"], args["end_y"], bounds)
        if (start_x, start_y) == (end_x, end_y):
            raise Refused("Drag endpoints must differ")
    start = start_x | (start_y << 16)
    # A real cursor outside the target can clear synthetic hover before the next draw.
    # Refresh the position just before each button transition.
    yield WM_MOUSEMOVE, 0, start, PHASE_PAUSE
    yield WM_MOUSEMOVE, 0, start, 0
    yield WM_LBUTTONDOWN, MK_LBUTTON, start, PHASE_PAUSE
    if action == "drag":
        previous = start
        for step in range(1, DRAG_STEPS + 1):
            x = round(start_x + (end_x - start_x) * step / DRAG_STEPS)
            y = round(start_y + (end_y - start_y) * step / DRAG_STEPS)
            packed = x | (y << 16)
            if packed != previous:
                pause = PHASE_PAUSE if (x, y) == (end_x, end_y) else DRAG_PAUSE
                yield WM_MOUSEMOVE, MK_LBUTTON, packed, pause
                previous = packed
    end = end_x | (end_y << 16)
    yield WM_MOUSEMOVE, MK_LBUTTON, end, 0
    yield WM_LBUTTONUP, 0, end, PHASE_PAUSE


def _check_exposed_client(hwnd, geo, bounds):
    cursor = W.POINT()
    if not _physical_cursor(C.byref(cursor)):
        raise Refused("Physical pointer position is unavailable")
    left, top, width, height = bounds
    x, y = cursor.x - geo.outer[0] - left, cursor.y - geo.outer[1] - top
    if 0 <= x < width and 0 <= y < height:
        exposed = _window_at_physical_point(cursor)
        if not exposed or exposed == hwnd:
            raise Refused("Physical pointer may be over the target's exposed client area")


def _packet_input(target, geo, action, bounds, messages, check, packet_guard, imgui_drag):
    hwnd = target.hwnd
    start, end = messages[0][2], messages[-1][2]
    packet = [(WM_MOUSEMOVE, 0, start), (WM_LBUTTONDOWN, MK_LBUTTON, start)]
    if action == "drag":
        packet.append((WM_MOUSEMOVE, MK_LBUTTON, end))
    if imgui_drag:
        x = geo.outer[0] + bounds[0] + (end & 0xFFFF)
        y = geo.outer[1] + bounds[1] + (end >> 16)
        if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
            raise Refused("ImGui drag endpoint exceeds the signed screen coordinate range")
        screen_end = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        # ImGui can defer a wheel event after pointer movement to the next draw,
        # allowing a held drag to update before release. Other apps may scroll.
        packet.extend((WM_MOUSEWHEEL, ((delta & 0xFFFF) << 16) | MK_LBUTTON, screen_end)
                      for delta in (1, -1))
    packet.append((WM_LBUTTONUP, 0, end))
    check()
    reply = C.c_size_t()
    if not _send_message(hwnd, WM_NULL, 0, 0, SEND_FLAGS, SEND_TIMEOUT_MS, C.byref(reply)):
        raise Refused("Target did not respond to the pointer readiness check")
    if _client_bounds(target, geo) != bounds:
        raise Refused("Client geometry changed before pointer input")
    check()
    _check_exposed_client(hwnd, geo, bounds)

    attempted = False
    possibly_pressed = False
    try:
        for message, wparam, lparam in packet:
            packet_guard()
            if window_owner(hwnd) != (target.thread, target.pid) or u.GetForegroundWindow() == hwnd:
                raise Refused("Window identity or background status changed during pointer input")
            _check_exposed_client(hwnd, geo, bounds)
            attempted = True
            if message == WM_LBUTTONDOWN:
                possibly_pressed = True
            if not _post_message(hwnd, message, wparam, lparam):
                raise UnknownOutcome("Posting a pointer message failed")
        check()
        if _client_bounds(target, geo) != bounds:
            raise Refused("Client geometry changed during pointer input")
        time.sleep(PHASE_PAUSE)
        check()
    except Exception as error:
        if not attempted:
            raise
        note = ""
        if possibly_pressed:
            note = (" The app may still consider the mouse button down. "
                    "Stop and inspect the app manually before continuing.")
        raise UnknownOutcome(f"Queued pointer input was interrupted after dispatch began.{note}") from error
    return {"dispatched": True, "verified": False, "queued": True}


def dispatch_input(target, geo, action, args, check, *, packet_guard=None, imgui_drag=False):
    """Send approved messages and require independent readback of app state."""
    expected = {
        "click": {"x", "y"},
        "drag": {"x", "y", "end_x", "end_y"},
        "type": {"text"},
    }
    if action not in expected or set(args) != expected[action]:
        raise Refused("Unsupported message input action or arguments")
    if imgui_drag and (action != "drag" or packet_guard is None):
        raise Refused("ImGui pointer delivery requires a guarded drag")
    check()
    bounds = _client_bounds(target, geo)
    messages = tuple(_sequence(action, args, bounds))
    if packet_guard is not None and action in {"click", "drag"}:
        return _packet_input(target, geo, action, bounds, messages, check, packet_guard, imgui_drag)
    attempted = False
    possibly_pressed = False
    try:
        for message, wparam, lparam, pause in messages:
            check()
            if _client_bounds(target, geo) != bounds:
                raise Refused("Client geometry changed during message input")
            check()
            reply = C.c_size_t()
            C.set_last_error(0)
            attempted = True
            if message == WM_LBUTTONDOWN:
                possibly_pressed = True
            if not _send_message(target.hwnd, message, wparam, lparam, SEND_FLAGS,
                                 SEND_TIMEOUT_MS, C.byref(reply)):
                raise UnknownOutcome("Window input message failed or timed out")
            if message == WM_LBUTTONUP:
                possibly_pressed = False
            if pause:
                time.sleep(pause)
        check()
        if _client_bounds(target, geo) != bounds:
            raise Refused("Client geometry changed during message input")
        check()
    except Exception as error:
        if possibly_pressed:
            reason = (str(error) if isinstance(error, UnknownOutcome)
                      else "Message input was interrupted after dispatch began")
            raise UnknownOutcome(
                f"{reason}. The app may still consider the mouse button down. "
                "Stop and inspect the app manually before continuing."
            ) from error
        if isinstance(error, UnknownOutcome):
            raise
        if attempted:
            raise UnknownOutcome("Message input was interrupted after dispatch began") from error
        raise
    return {"dispatched": True, "verified": False}
