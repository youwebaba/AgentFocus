"""Win32 identity, geometry and revocation primitives used by the broker."""

import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
import os
from pathlib import Path
import threading


class Refused(RuntimeError):
    """A request was rejected without dispatching a mutation."""


class UnknownOutcome(RuntimeError):
    """A dispatched mutation might have taken effect."""


u = C.WinDLL("user32", use_last_error=True)
k = C.WinDLL("kernel32", use_last_error=True)
a = C.WinDLL("advapi32", use_last_error=True)
d = C.WinDLL("dwmapi", use_last_error=True)
POINTER = C.POINTER
ENUM = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
WIN_EVENT = C.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD)


def api(dll, name, result, *params):
    function = getattr(dll, name)
    function.argtypes = list(params)
    function.restype = result
    return function


api(u, "EnumWindows", W.BOOL, ENUM, W.LPARAM)
api(u, "IsWindowVisible", W.BOOL, W.HWND)
api(u, "IsIconic", W.BOOL, W.HWND)
api(u, "GetAncestor", W.HWND, W.HWND, W.UINT)
api(u, "GetWindowThreadProcessId", W.DWORD, W.HWND, POINTER(W.DWORD))
api(u, "GetClassNameW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
api(u, "GetWindowTextW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
api(u, "GetWindowRect", W.BOOL, W.HWND, POINTER(W.RECT))
api(u, "GetDpiForWindow", W.UINT, W.HWND)
api(u, "GetWindowDisplayAffinity", W.BOOL, W.HWND, POINTER(W.DWORD))
api(u, "GetForegroundWindow", W.HWND)
api(u, "SetWinEventHook", W.HANDLE, W.DWORD, W.DWORD, W.HMODULE, WIN_EVENT,
    W.DWORD, W.DWORD, W.DWORD)
api(u, "UnhookWinEvent", W.BOOL, W.HANDLE)
api(u, "PeekMessageW", W.BOOL, POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT)
api(u, "DispatchMessageW", W.LPARAM, POINTER(W.MSG))
api(u, "GetCursorPos", W.BOOL, POINTER(W.POINT))
api(u, "GetThreadDpiAwarenessContext", W.HANDLE)
api(u, "AreDpiAwarenessContextsEqual", W.BOOL, W.HANDLE, W.HANDLE)
api(u, "SetThreadDpiAwarenessContext", W.HANDLE, W.HANDLE)
api(d, "DwmGetWindowAttribute", C.c_long, W.HWND, W.DWORD, W.LPVOID, W.DWORD)
api(k, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
api(k, "CloseHandle", W.BOOL, W.HANDLE)
api(k, "GetProcessTimes", W.BOOL, W.HANDLE, *([POINTER(W.FILETIME)] * 4))
api(k, "GetProcessInformation", W.BOOL, W.HANDLE, C.c_int, W.LPVOID, W.DWORD)
api(k, "GetCurrentProcess", W.HANDLE)
api(k, "QueryFullProcessImageNameW", W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, POINTER(W.DWORD))
api(k, "ProcessIdToSessionId", W.BOOL, W.DWORD, POINTER(W.DWORD))
api(k, "GetWindowsDirectoryW", W.UINT, W.LPWSTR, W.UINT)
api(k, "CreateEventW", W.HANDLE, W.LPVOID, W.BOOL, W.BOOL, W.LPCWSTR)
api(k, "SetEvent", W.BOOL, W.HANDLE)
api(k, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
api(a, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, POINTER(W.HANDLE))
api(a, "GetTokenInformation", W.BOOL, W.HANDLE, C.c_int, W.LPVOID, W.DWORD, POINTER(W.DWORD))
api(a, "GetSidSubAuthorityCount", POINTER(C.c_ubyte), W.LPVOID)
api(a, "GetSidSubAuthority", POINTER(W.DWORD), W.LPVOID, W.DWORD)
api(a, "GetLengthSid", W.DWORD, W.LPVOID)

BLOCKED_EXES = {
    "agentfocusnative.exe", "antimalware service executable.exe", "capturewgc.exe",
    "consent.exe", "credentialui.exe", "credentialuibroker.exe", "easyanticheat.exe",
    "easyanticheat_eos.exe", "lsass.exe", "msmpeng.exe", "python.exe", "pythonw.exe",
    "securityhealthsystray.exe", "vgc.exe", "vgtray.exe", "winlogon.exe",
}
BLOCKED_CLASSES = {"shell_traywnd", "shell_secondarytraywnd", "progman", "workerw"}
BROKER_ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Identity:
    hwnd: int
    pid: int
    created: int
    thread: int
    window_class: str
    exe: str


@dataclass(frozen=True)
class Geometry:
    outer: tuple[int, int, int, int]
    dpi: int
    extended: tuple[int, int, int, int] | None

    @property
    def shape(self):
        return (*dimensions(self.outer), self.dpi)


def dimensions(rect):
    left, top, right, bottom = rect
    return right - left, bottom - top


def window_owner(hwnd):
    pid = W.DWORD()
    thread = u.GetWindowThreadProcessId(hwnd, C.byref(pid))
    if not thread or not pid.value:
        raise Refused("Window closed or unavailable")
    return thread, pid.value


def session(pid):
    number = W.DWORD()
    if not k.ProcessIdToSessionId(pid, C.byref(number)):
        raise Refused("Process session unavailable")
    return number.value


def token_info(token, field):
    size = W.DWORD()
    a.GetTokenInformation(token, field, None, 0, C.byref(size))
    if not 0 < size.value <= 4096:
        raise Refused("Windows process token information unavailable")
    data = C.create_string_buffer(size.value)
    if not a.GetTokenInformation(token, field, data, size, C.byref(size)):
        raise Refused("Windows process token information unavailable")
    return data


def process_security(process):
    token = W.HANDLE()
    if not a.OpenProcessToken(process, 8, C.byref(token)):
        raise Refused("Windows process token unavailable")
    try:
        integrity_data = token_info(token, 25)
        integrity_sid = C.cast(integrity_data, POINTER(W.LPVOID))[0]
        count = a.GetSidSubAuthorityCount(integrity_sid)[0]
        if not count:
            raise Refused("Invalid integrity token")
        integrity = a.GetSidSubAuthority(integrity_sid, count - 1)[0]
        user_data = token_info(token, 1)
        user_sid = C.cast(user_data, POINTER(W.LPVOID))[0]
        user_length = a.GetLengthSid(user_sid)
        if not 0 < user_length <= 68:
            raise Refused("Invalid user token")
        return integrity, C.string_at(user_sid, user_length)
    finally:
        k.CloseHandle(token)


def process(pid):
    if pid == os.getpid() or not session(pid) or session(pid) != session(os.getpid()):
        raise Refused("Process is outside the broker's desktop session")
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        raise Refused("Process identity is inaccessible")
    try:
        protection = W.DWORD()
        if not k.GetProcessInformation(handle, 7, C.byref(protection), C.sizeof(protection)):
            raise Refused("Process protection level unavailable")
        if protection.value != 0xFFFFFFFE:
            raise Refused("Protected process is unavailable")
        target_security = process_security(handle)
        if target_security[0] >= 0x3000 or target_security != process_security(k.GetCurrentProcess()):
            raise Refused("Target and broker must share the same user and non-elevated integrity level")
        times = [W.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(handle, *(C.byref(time) for time in times)) or (
            times[1].dwHighDateTime or times[1].dwLowDateTime
        ):
            raise Refused("Process start time unavailable")
        exe = C.create_unicode_buffer(32768)
        size = W.DWORD(len(exe))
        if not k.QueryFullProcessImageNameW(handle, 0, exe, C.byref(size)):
            raise Refused("Executable path unavailable")
        path = Path(exe.value)
        name = path.name.casefold()
        win = C.create_unicode_buffer(32768)
        if not k.GetWindowsDirectoryW(win, len(win)):
            raise Refused("System directory unavailable")
        if name in BLOCKED_EXES or path.is_relative_to(Path(win.value)):
            raise Refused("System or AgentFocus helper process is unavailable")
        if path.is_relative_to(BROKER_ROOT / "bin") and name not in {"fixture.exe", "canvasfixture.exe"}:
            raise Refused("AgentFocus helper process is unavailable")
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return created, str(path)
    finally:
        k.CloseHandle(handle)


def identity(hwnd, pid):
    thread, actual = window_owner(hwnd)
    if actual != pid or u.GetAncestor(hwnd, 2) != hwnd or not u.IsWindowVisible(hwnd):
        raise Refused("Target must be the specified visible top-level window")
    kind = C.create_unicode_buffer(256)
    if not u.GetClassNameW(hwnd, kind, len(kind)) or kind.value.casefold() in BLOCKED_CLASSES:
        raise Refused("Window class unavailable or excluded")
    cloaked = W.DWORD()
    if d.DwmGetWindowAttribute(hwnd, 14, C.byref(cloaked), C.sizeof(cloaked)) or cloaked.value:
        raise Refused("Window is cloaked or cloak status is unavailable")
    affinity = W.DWORD()
    if not u.GetWindowDisplayAffinity(hwnd, C.byref(affinity)) or affinity.value:
        raise Refused("Window capture protection is enabled or cannot be determined")
    created, exe = process(pid)
    if window_owner(hwnd) != (thread, pid):
        raise Refused("Window identity changed")
    return Identity(hwnd, pid, created, thread, kind.value, exe)


def windows(pid=None, executable=None):
    found = []

    @ENUM
    def collect(hwnd, _):
        if len(found) >= 50:
            return False
        if not u.IsWindowVisible(hwnd):
            return True
        try:
            _, actual = window_owner(hwnd)
            if pid is not None and actual != pid:
                return True
            target = identity(hwnd, actual)
            name = Path(target.exe).name
            if executable is None or name.casefold() == executable.casefold():
                found.append({"hwnd": hwnd, "pid": actual, "executable": name})
        except Refused:
            pass
        return True

    u.EnumWindows(collect, 0)
    return found


def title(hwnd):
    buffer = C.create_unicode_buffer(181)
    u.GetWindowTextW(hwnd, buffer, len(buffer))
    return "".join(char if char.isprintable() else " " for char in buffer.value)


def geometry(hwnd):
    context = C.c_void_p(-4)
    previous = u.SetThreadDpiAwarenessContext(context)
    if not previous or not u.AreDpiAwarenessContextsEqual(u.GetThreadDpiAwarenessContext(), context):
        raise Refused("Per-monitor physical pixel coordinates are unavailable")
    try:
        outer, extended = W.RECT(), W.RECT()
        dpi = u.GetDpiForWindow(hwnd)
        if not dpi or not u.GetWindowRect(hwnd, C.byref(outer)) or u.IsIconic(hwnd):
            raise Refused("Window is minimized or its geometry is unavailable")
        visible = None
        if not d.DwmGetWindowAttribute(hwnd, 9, C.byref(extended), C.sizeof(extended)):
            visible = (extended.left, extended.top, extended.right, extended.bottom)
        bounds = (outer.left, outer.top, outer.right, outer.bottom)
        width, height = dimensions(bounds)
        if min(width, height) <= 0 or width * height > 16_000_000:
            raise Refused("Window dimensions are unsupported")
        return Geometry(bounds, dpi, visible)
    finally:
        u.SetThreadDpiAwarenessContext(previous)


def foreground():
    hwnd = u.GetForegroundWindow()
    try:
        pid = window_owner(hwnd)[1] if hwnd else None
    except Refused:
        pid = None
    return hwnd, pid


def cursor():
    point = W.POINT()
    if not u.GetCursorPos(C.byref(point)):
        raise Refused("Cursor telemetry unavailable")
    return point.x, point.y


class Event:
    def __init__(self, name):
        C.set_last_error(0)
        self.handle = k.CreateEventW(None, True, False, name)
        error = C.get_last_error()
        if not self.handle:
            raise Refused("Unable to establish an exclusive session guard")
        if error == 183:
            self.close()
            raise Refused("This application window already has a pending or active attachment")
        self.name = name

    def revoked(self):
        return not self.handle or k.WaitForSingleObject(self.handle, 0) != 258

    def signal(self):
        if self.handle:
            k.SetEvent(self.handle)

    def close(self):
        if self.handle:
            k.CloseHandle(self.handle)
            self.handle = None


class ForegroundWatch:
    """Observe foreground events generated by threads of the target PID only."""

    def __init__(self, pid, guard):
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.activated = threading.Event()
        self.installed = False

        @WIN_EVENT
        def activate(*_):
            self.activated.set()
            guard.signal()

        def run():
            message = W.MSG()
            try:
                hook = u.SetWinEventHook(3, 3, None, activate, pid, 0, 0)
                self.installed = bool(hook)
                self.ready.set()
                if hook:
                    try:
                        while not self.stop.is_set():
                            while u.PeekMessageW(C.byref(message), None, 0, 0, 1):
                                u.DispatchMessageW(C.byref(message))
                            self.stop.wait(0.005)
                    finally:
                        u.UnhookWinEvent(hook)
            finally:
                self.ready.set()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        if not self.ready.wait(1) or not self.installed:
            self.close()
            raise Refused("Target foreground event listener is unavailable")

    def close(self):
        self.stop.set()
        self.thread.join()
