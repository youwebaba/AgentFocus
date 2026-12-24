using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;

internal static class AgentFocus
{
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern IntPtr GetAncestor(IntPtr hwnd, uint flags);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] private static extern bool IsChild(IntPtr parent, IntPtr child);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr hwnd, StringBuilder name, int capacity);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] private static extern IntPtr GetWindowLongPtr(IntPtr hwnd, int index);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint message, IntPtr wparam, string lparam, uint flags, uint timeout, out UIntPtr result);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr hwnd, out Rect bounds);
    [DllImport("user32.dll")] private static extern bool PrintWindow(IntPtr hwnd, IntPtr dc, uint flags);
    [DllImport("kernel32.dll")] private static extern IntPtr OpenProcess(uint access, bool inherit, uint processId);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] private static extern bool GetProcessTimes(IntPtr process, out long created, out long exited, out long kernel, out long user);

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect
    {
        public int Left, Top, Right, Bottom;
        public int Width { get { return Right - Left; } }
        public int Height { get { return Bottom - Top; } }
    }

    private sealed class Snapshot
    {
        public readonly List<object> Controls = new List<object>();
        public readonly Dictionary<string, AutomationElement> Elements = new Dictionary<string, AutomationElement>();
        public bool Sensitive;
        public bool Truncated;
        public int Visited;
    }

    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 40000000 };
    private static Dictionary<string, object> request;
    private static IntPtr target;
    private static uint pid;
    private static long created;
    private static EventWaitHandle guard;
    private static bool deliveryStarted;

    private static Rect ValidateTarget(bool requireBackground)
    {
        if (guard.WaitOne(0)) throw new InvalidOperationException("Permission revoked");
        uint owner;
        if (GetWindowThreadProcessId(target, out owner) == 0 || owner != pid || GetAncestor(target, 2) != target)
            throw new InvalidOperationException("Window identity changed");
        IntPtr process = OpenProcess(0x1000, false, pid);
        if (process == IntPtr.Zero) throw new InvalidOperationException("Process identity unavailable");
        try
        {
            long actual, exited, kernel, user;
            if (!GetProcessTimes(process, out actual, out exited, out kernel, out user) || actual != created || exited != 0)
                throw new InvalidOperationException("Process identity changed");
        }
        finally { CloseHandle(process); }
        if (requireBackground) RequireBackground();
        Rect bounds;
        if (!IsWindowVisible(target) || IsIconic(target) || !GetWindowRect(target, out bounds))
            throw new InvalidOperationException("Window must be visible and restored");
        if (bounds.Width <= 0 || bounds.Height <= 0 ||
            bounds.Width != Convert.ToInt32(request["width"]) || bounds.Height != Convert.ToInt32(request["height"]) ||
            GetDpiForWindow(target) != Convert.ToUInt32(request["dpi"]))
            throw new InvalidOperationException("Window size or DPI changed; inspect or capture again");
        return bounds;
    }

    private static string ClassName(IntPtr hwnd)
    {
        var name = new StringBuilder(256);
        return hwnd != IntPtr.Zero && GetClassName(hwnd, name, name.Capacity) > 0 ? name.ToString() : "";
    }

    private static bool IsEditClass(string name)
    {
        return name.Equals("Edit", StringComparison.OrdinalIgnoreCase) ||
            name.StartsWith("WindowsForms10.EDIT.", StringComparison.OrdinalIgnoreCase);
    }

    private static bool IsButtonClass(string name)
    {
        return name.Equals("Button", StringComparison.OrdinalIgnoreCase) ||
            name.StartsWith("WindowsForms10.BUTTON.", StringComparison.OrdinalIgnoreCase);
    }

    private static bool IsSensitive(AutomationElement.AutomationElementInformation info)
    {
        if (info.IsPassword) return true;
        var child = new IntPtr(info.NativeWindowHandle);
        if (IsEditClass(ClassName(child)) && (GetWindowLongPtr(child, -16).ToInt64() & 0x20) != 0)
            return true;
        if (info.ControlType != ControlType.Edit) return false;
        string description = (info.Name + " " + info.AutomationId).ToLowerInvariant();
        return description.Contains("password") || description.Contains("passcode") || description.Contains("one-time code") ||
            description.Contains("secret") || description.Contains("credential") || description.Contains("api key");
    }

    private static void Walk(AutomationElement element, Rect bounds, Snapshot snapshot, int depth)
    {
        if (element == null) return;
        if (depth > 14 || snapshot.Visited >= 300)
        {
            snapshot.Truncated = true;
            return;
        }
        snapshot.Visited++;
        var info = element.Current;
        if (IsSensitive(info))
        {
            snapshot.Sensitive = true;
            return;
        }
        var id = String.Join(".", element.GetRuntimeId());
        var patterns = new List<string>();
        foreach (var pattern in element.GetSupportedPatterns()) patterns.Add(pattern.ProgrammaticName);
        patterns.Sort(StringComparer.Ordinal);
        object valuePattern;
        string value = null;
        if (element.TryGetCurrentPattern(ValuePattern.Pattern, out valuePattern))
            value = ((ValuePattern)valuePattern).Current.Value;
        var rect = info.BoundingRectangle;
        object relative = rect.IsEmpty ? null : (object)new
        {
            x = rect.X - bounds.Left, y = rect.Y - bounds.Top, width = rect.Width, height = rect.Height
        };
        snapshot.Controls.Add(new
        {
            id = id, name = info.Name, type = info.ControlType.ProgrammaticName, enabled = info.IsEnabled,
            value = value, patterns = patterns, depth = depth, bounds = relative
        });
        snapshot.Elements.Add(id, element);
        var walker = TreeWalker.ControlViewWalker;
        for (var child = walker.GetFirstChild(element); child != null; child = walker.GetNextSibling(child))
        {
            Walk(child, bounds, snapshot, depth + 1);
            if (snapshot.Visited >= 300)
            {
                snapshot.Truncated = true;
                break;
            }
        }
    }

    private static void RequireSameOrigin(Rect before, Rect after)
    {
        if (before.Left != after.Left || before.Top != after.Top)
            throw new InvalidOperationException("Window moved during operation; refresh and retry");
    }

    private static bool JsonEquals(object expected, object actual)
    {
        var left = expected as IDictionary<string, object>;
        var right = actual as IDictionary<string, object>;
        if (left != null && right != null)
        {
            if (left.Count != right.Count) return false;
            foreach (var pair in left)
            {
                object value;
                if (!right.TryGetValue(pair.Key, out value) || !JsonEquals(pair.Value, value)) return false;
            }
            return true;
        }
        var leftItems = expected as System.Collections.IList;
        var rightItems = actual as System.Collections.IList;
        if (leftItems != null && rightItems != null)
        {
            if (leftItems.Count != rightItems.Count) return false;
            for (int i = 0; i < leftItems.Count; i++)
                if (!JsonEquals(leftItems[i], rightItems[i])) return false;
            return true;
        }
        if (expected is int || expected is long || expected is double || expected is decimal)
            return (actual is int || actual is long || actual is double || actual is decimal)
                && Convert.ToDouble(expected) == Convert.ToDouble(actual);
        return Object.Equals(expected, actual);
    }

    private static AutomationElement SelectPoint(Snapshot snapshot, Rect bounds)
    {
        int x = Convert.ToInt32(request["x"]), y = Convert.ToInt32(request["y"]);
        if (x < 0 || y < 0 || x >= bounds.Width || y >= bounds.Height)
            throw new InvalidOperationException("Coordinate outside target window");
        var point = new System.Windows.Point(x + bounds.Left, y + bounds.Top);
        AutomationElement selected = null;
        foreach (var candidate in snapshot.Elements.Values)
        {
            var info = candidate.Current;
            var child = new IntPtr(info.NativeWindowHandle);
            if (info.ControlType != ControlType.Button || !info.IsEnabled || info.IsOffscreen ||
                !info.BoundingRectangle.Contains(point) || !IsChild(target, child) || !IsButtonClass(ClassName(child)))
                continue;
            if (selected != null) throw new InvalidOperationException("Coordinate identifies multiple child buttons");
            selected = candidate;
        }
        if (selected == null) throw new InvalidOperationException("Coordinate does not identify a supported child button");
        return selected;
    }

    private static IntPtr ValidateChild(AutomationElement.AutomationElementInformation control, bool edit)
    {
        var child = new IntPtr(control.NativeWindowHandle);
        uint owner;
        if (control.ControlType != (edit ? ControlType.Edit : ControlType.Button) ||
            !control.IsEnabled || control.IsOffscreen || IsSensitive(control) ||
            !IsChild(target, child) || !IsWindowVisible(child) || !IsWindowEnabled(child) ||
            GetWindowThreadProcessId(child, out owner) == 0 || owner != pid)
            throw new InvalidOperationException("Target control is unavailable, disabled or sensitive");
        string name = ClassName(child);
        if (edit ? !IsEditClass(name) : !IsButtonClass(name))
            throw new InvalidOperationException("Unsupported native child class");
        var style = GetWindowLongPtr(child, -16).ToInt64();
        if (edit && (style & 0x800) != 0)
            throw new InvalidOperationException("Control is readonly");
        bool winFormsOwnerDrawn = (style & 0xf) == 0xb && name.StartsWith("WindowsForms10.BUTTON.", StringComparison.OrdinalIgnoreCase);
        if (!edit && (style & 0xf) > 1 && !winFormsOwnerDrawn)
            throw new InvalidOperationException("Unsupported button style");
        return child;
    }

    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr window, uint command);
    private static IntPtr originalForeground;
    private static bool foregroundChangeObserved;

    private static void RequireBackground()
    {
        for (int attempt = 0; attempt < 7; attempt++)
        {
            IntPtr current = GetForegroundWindow();
            uint owner;
            if (current != IntPtr.Zero && GetWindowThreadProcessId(current, out owner) != 0)
            {
                foregroundChangeObserved |= current != originalForeground;
                for (int depth = 0; current != IntPtr.Zero && depth < 32; depth++)
                {
                    GetWindowThreadProcessId(current, out owner);
                    if (owner == pid || current == target || GetAncestor(current, 3) == target)
                        throw new InvalidOperationException("Target is foreground; refusing interruption");
                    current = GetWindow(current, 4); // GW_OWNER
                }
                if (current == IntPtr.Zero) return;
                break;
            }
            if (attempt < 6) System.Threading.Thread.Sleep(10);
        }
        throw new InvalidOperationException("Foreground window ownership unavailable");
    }

    private static object Mutate(string action, Snapshot snapshot, Rect bounds)
    {
        object expected;
        if (request.TryGetValue("expected_controls", out expected) &&
            !JsonEquals(expected, Json.DeserializeObject(Json.Serialize(snapshot.Controls))))
            throw new InvalidOperationException("Controls changed; inspect or capture again");
        bool point = action == "click_at", edit = action == "set_value";
        AutomationElement element;
        if (point)
        {
            if (snapshot.Truncated) throw new InvalidOperationException("Cannot resolve point in a truncated control tree");
            element = SelectPoint(snapshot, bounds);
        }
        else if (!snapshot.Elements.TryGetValue((string)request["id"], out element))
            throw new InvalidOperationException("Target not found; inspect again");

        object pattern;
        string value = null;
        if (edit)
        {
            value = (string)request["value"];
            if (value == null || value.Length > 65535 || value.IndexOf('\0') >= 0)
                throw new InvalidOperationException("Invalid native edit value");
            if (!element.TryGetCurrentPattern(ValuePattern.Pattern, out pattern) || ((ValuePattern)pattern).Current.IsReadOnly)
                throw new InvalidOperationException("Editable ValuePattern unavailable");
        }
        else if (!element.TryGetCurrentPattern(InvokePattern.Pattern, out pattern))
            throw new InvalidOperationException("InvokePattern unavailable");

        var control = element.Current;
        var child = ValidateChild(control, edit);
        RequireSameOrigin(bounds, ValidateTarget(true));
        if (point)
        {
            int x = Convert.ToInt32(request["x"]), y = Convert.ToInt32(request["y"]);
            if (!control.BoundingRectangle.Contains(new System.Windows.Point(bounds.Left + x, bounds.Top + y)))
                throw new InvalidOperationException("Control moved; inspect or capture again");
        }
        RequireSameOrigin(bounds, ValidateTarget(true));
        if (guard.WaitOne(0)) throw new InvalidOperationException("Permission revoked");
        deliveryStarted = true;
        UIntPtr result;
        if (SendMessageTimeout(child, edit ? 0x000Cu : 0x00F5u, IntPtr.Zero, value, 0x22, 1000, out result) == IntPtr.Zero)
            throw new InvalidOperationException("Native message did not complete");
        if (!edit) return new { invoked = true, verified = false, note = "Inspect again to verify application outcome" };
        if (result == UIntPtr.Zero) throw new InvalidOperationException("Target reported failure for WM_SETTEXT");
        if (guard.WaitOne(0)) throw new InvalidOperationException("Permission revoked before readback");
        ValidateTarget(true);
        ValidateChild(element.Current, true);
        if (((ValuePattern)pattern).Current.Value != value) throw new InvalidOperationException("Value readback mismatch");
        return new { verified = true, value = value };
    }

    private static object Screenshot(Rect bounds)
    {
        if ((long)bounds.Width * bounds.Height > 16000000) throw new InvalidOperationException("Unsupported dimensions");
        using (var bitmap = new Bitmap(bounds.Width, bounds.Height))
        using (var graphics = Graphics.FromImage(bitmap))
        {
            RequireSameOrigin(bounds, ValidateTarget(true));
            var dc = graphics.GetHdc();
            try
            {
                if (!PrintWindow(target, dc, 2)) throw new InvalidOperationException("Background capture unavailable");
            }
            finally { graphics.ReleaseHdc(dc); }
            using (var stream = new MemoryStream())
            {
                bitmap.Save(stream, ImageFormat.Png);
                return new { image = Convert.ToBase64String(stream.ToArray()), width = bounds.Width, height = bounds.Height };
            }
        }
    }

    [STAThread]
    private static int Main()
    {
        try
        {
            SetProcessDpiAwarenessContext(new IntPtr(-4));
            Console.SetIn(new System.IO.StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false, true)));
            Console.SetOut(new System.IO.StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true });
            var line = Console.ReadLine();
            if (String.IsNullOrEmpty(line) || line.Length > 2000000)
                throw new InvalidOperationException("Missing or oversized request");
            request = Json.Deserialize<Dictionary<string, object>>(line);
            target = new IntPtr(Convert.ToInt64(request["hwnd"]));
            pid = Convert.ToUInt32(request["pid"]);
            created = Convert.ToInt64(request["created"]);
            var action = (string)request["action"];
            bool mutation = action == "set_value" || action == "invoke" || action == "click_at";
            if (!mutation && action != "inspect" && action != "screenshot") throw new InvalidOperationException("Unsupported action");
            using (guard = EventWaitHandle.OpenExisting((string)request["guard"], System.Security.AccessControl.EventWaitHandleRights.Synchronize))
            {
                var foreground = GetForegroundWindow();
                originalForeground = foreground;
                Point cursorBefore, cursorAfter;
                bool haveBefore = GetCursorPos(out cursorBefore);
                var bounds = ValidateTarget(action != "inspect");
                var snapshot = new Snapshot();
                Walk(AutomationElement.FromHandle(target), bounds, snapshot, 0);
                RequireSameOrigin(bounds, ValidateTarget(action != "inspect"));
                object result;
                if (action == "inspect")
                    result = new
                    {
                        controls = snapshot.Controls, truncated = snapshot.Truncated, width = bounds.Width,
                        height = bounds.Height, dpi = GetDpiForWindow(target), sensitive_controls_detected = snapshot.Sensitive
                    };
                else if (action == "screenshot")
                {
                    if (snapshot.Sensitive || snapshot.Truncated)
                        throw new InvalidOperationException("Capture unavailable when controls are sensitive or cannot be fully checked");
                    result = Screenshot(bounds);
                }
                else result = Mutate(action, snapshot, bounds);
                ValidateTarget(action != "inspect");
                var after = GetForegroundWindow();
                bool haveAfter = GetCursorPos(out cursorAfter);
                Console.WriteLine(Json.Serialize(new
                {
                    result = result, focus_unchanged = !foregroundChangeObserved && foreground != IntPtr.Zero && foreground == after, foreground_before = foreground.ToInt64(), foreground_after = after.ToInt64(),
                    cursor_before = haveBefore ? (object)new { x = cursorBefore.X, y = cursorBefore.Y } : null,
                    cursor_after = haveAfter ? (object)new { x = cursorAfter.X, y = cursorAfter.Y } : null,
                    cursor_unchanged = haveBefore && haveAfter ? (bool?)(cursorBefore == cursorAfter) : null
                }));
                return 0;
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine((deliveryStarted ? "Outcome unknown: " : "") + error.Message);
            return 1;
        }
    }
}
