using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;

internal static class CanvasFixture
{
    private const string CanvasClass = "AgentFocus.CanvasFixture";
    private const string CoverClass = "AgentFocus.CanvasCover";
    private const int CopyDataMessage = 0x004A;
    private const int ProtocolId = 0x41464331;
    private const uint Synchronize = 0x00100000;
    private static readonly WindowProcedure Procedure = WndProc;
    private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
    private static string mode = "normal";
    private static int revision;
    private static string action = "none";
    private static string logicalText = "";
    private static int markerX = -1, markerY = -1;
    private static int tileX = 155, tileY = 127;
    private static int zoom = 20;
    private static bool alternate;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct WindowClass
    {
        public uint style;
        public WindowProcedure procedure;
        public int classExtra, windowExtra;
        public IntPtr instance, icon, cursor, background;
        public string menu, name;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Point { public int x, y; }

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { public int left, top, right, bottom; }

    [StructLayout(LayoutKind.Sequential)]
    private struct Message
    {
        public IntPtr hwnd;
        public uint message;
        public IntPtr wParam, lParam;
        public uint time;
        public Point point;
        public uint reserved;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Paint
    {
        public IntPtr dc;
        public int erase;
        public Rect area;
        public int restore, incUpdate;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 32)]
        public byte[] reserved;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct CopyData
    {
        public IntPtr id;
        public uint byteCount;
        public IntPtr data;
    }

    [UnmanagedFunctionPointer(CallingConvention.Winapi)]
    private delegate IntPtr WindowProcedure(IntPtr hwnd, uint message, IntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr GetModuleHandle(string name);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr OpenEvent(uint access, bool inherit, string name);
    [DllImport("kernel32.dll")] private static extern uint WaitForSingleObject(IntPtr handle, uint ms);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern ushort RegisterClass(ref WindowClass cls);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr CreateWindowEx(
        uint exStyle, string cls, string title, uint style, int x, int y, int width, int height,
        IntPtr parent, IntPtr menu, IntPtr instance, IntPtr parameter);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr DefWindowProc(IntPtr hwnd, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetMessage(out Message message, IntPtr hwnd, uint min, uint max);
    [DllImport("user32.dll")] private static extern bool TranslateMessage(ref Message message);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr DispatchMessage(ref Message message);
    [DllImport("user32.dll")] private static extern void PostQuitMessage(int exitCode);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr window, uint command);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr hwnd, out Rect rect);
    [DllImport("user32.dll")] private static extern bool GetClientRect(IntPtr hwnd, out Rect rect);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr hwnd, ref Point point);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern IntPtr BeginPaint(IntPtr hwnd, out Paint paint);
    [DllImport("user32.dll")] private static extern bool EndPaint(IntPtr hwnd, ref Paint paint);
    [DllImport("user32.dll")] private static extern bool InvalidateRect(IntPtr hwnd, IntPtr rect, bool erase);
    [DllImport("user32.dll")] private static extern IntPtr LoadCursor(IntPtr instance, IntPtr resource);

    private static int Main(string[] args)
    {
        CultureInfo.CurrentCulture = CultureInfo.InvariantCulture;
        CultureInfo.CurrentUICulture = CultureInfo.InvariantCulture;
        SetProcessDpiAwarenessContext(new IntPtr(-4));

        int left = 240, top = 180, width = 520, height = 320;
        if (args.Length == 1 && args[0] == "--ignore")
            mode = "ignore";
        else if (args.Length == 5 && args[0] == "--cover")
        {
            mode = "cover";
            if (!int.TryParse(args[1], out left) || !int.TryParse(args[2], out top)
                || !int.TryParse(args[3], out width) || !int.TryParse(args[4], out height)
                || width < 1 || height < 1 || width > 2000 || height > 2000)
                return 2;
        }
        else if (args.Length != 0)
            return 2;

        var instance = GetModuleHandle(null);
        var cls = new WindowClass {
            name = mode == "cover" ? CoverClass : CanvasClass,
            procedure = Procedure,
            instance = instance,
            cursor = LoadCursor(IntPtr.Zero, new IntPtr(32512))
        };
        if (RegisterClass(ref cls) == 0)
            return 3;
        // Frameless tool window plus no-activate. The cover remains opaque.
        var hwnd = CreateWindowEx(0x08000080u, cls.name, "AgentFocus Canvas Fixture", 0x80000000u,
            left, top, width, height, IntPtr.Zero, IntPtr.Zero, instance, IntPtr.Zero);
        if (hwnd == IntPtr.Zero)
            return 4;

        if (!SetWindowPos(hwnd, new IntPtr(1), 0, 0, 0, 0, 0x0053)) // HWND_BOTTOM | NOACTIVATE | SHOWWINDOW | NOMOVE | NOSIZE
            return 5;
        Message message;
        while (GetMessage(out message, IntPtr.Zero, 0, 0) > 0)
        {
            TranslateMessage(ref message);
            DispatchMessage(ref message);
        }
        return 0;
    }

    private static IntPtr WndProc(IntPtr hwnd, uint message, IntPtr wParam, IntPtr lParam)
    {
        switch (message)
        {
            case 0x0002: // WM_DESTROY
                PostQuitMessage(0);
                return IntPtr.Zero;
            case 0x0021: // WM_MOUSEACTIVATE
                return new IntPtr(4); // MA_NOACTIVATEANDEAT
            case 0x000D: // WM_GETTEXT, marshaled by Windows for cross-process reads
                if (mode != "cover")
                    return ReadState(hwnd, wParam, lParam);
                break;
            case CopyDataMessage:
                if (mode == "normal")
                {
                    try { return new IntPtr(Apply(hwnd, lParam)); }
                    catch (ArgumentException) { return new IntPtr(2); }
                    catch (OverflowException) { return new IntPtr(2); }
                    catch (FormatException) { return new IntPtr(2); }
                }
                // Ignore mode acknowledges delivery but refuses to update state.
                return mode == "ignore" ? new IntPtr(1) : IntPtr.Zero;
            case 0x000F: // WM_PAINT
                Draw(hwnd);
                return IntPtr.Zero;
            case 0x0014: // WM_ERASEBKGND
                return new IntPtr(1);
        }
        return DefWindowProc(hwnd, message, wParam, lParam);
    }

    private static string Bounds(Rect bounds)
    {
        return string.Join("|", bounds.left, bounds.top, bounds.right, bounds.bottom);
    }

    private static IntPtr ReadState(IntPtr hwnd, IntPtr capacity, IntPtr buffer)
    {
        Rect bounds;
        if (!GetWindowRect(hwnd, out bounds))
            return IntPtr.Zero;
        string value = string.Join("|", "AFC1", mode, revision, Bounds(bounds), action,
            markerX, markerY, tileX, tileY, alternate ? 1 : 0, zoom, Convert.ToBase64String(Utf8.GetBytes(logicalText)));
        if (capacity.ToInt64() <= value.Length || buffer == IntPtr.Zero)
            return IntPtr.Zero;
        char[] chars = (value + "\0").ToCharArray();
        Marshal.Copy(chars, 0, buffer, chars.Length);
        return new IntPtr(value.Length);
    }

    private static bool ClientPoint(IntPtr hwnd, Rect bounds, int offsetX, int offsetY)
    {
        Rect client;
        if (offsetX < 0 || offsetY < 0 || offsetX >= bounds.right - bounds.left || offsetY >= bounds.bottom - bounds.top
            || !GetClientRect(hwnd, out client))
            return false;
        var point = new Point { x = bounds.left + offsetX, y = bounds.top + offsetY };
        return ScreenToClient(hwnd, ref point) && point.x >= 0 && point.y >= 0
            && point.x < client.right && point.y < client.bottom;
    }

    private static bool TileHit(int offsetX, int offsetY)
    {
        return Math.Abs(offsetX - tileX) < zoom && Math.Abs(offsetY - tileY) < zoom;
    }

    private static bool IsBackground(IntPtr hwnd)
    {
        uint targetPid;
        GetWindowThreadProcessId(hwnd, out targetPid);
        if (targetPid == 0) return false;
        for (int attempt = 0; attempt < 7; attempt++)
        {
            IntPtr current = GetForegroundWindow();
            uint pid;
            if (current != IntPtr.Zero && GetWindowThreadProcessId(current, out pid) != 0)
            {
                for (int depth = 0; current != IntPtr.Zero && depth < 32; depth++)
                {
                    GetWindowThreadProcessId(current, out pid);
                    if (pid == targetPid) return false;
                    current = GetWindow(current, 4); // GW_OWNER
                }
                return current == IntPtr.Zero;
            }
            if (attempt < 6) System.Threading.Thread.Sleep(10);
        }
        return false;
    }

    private static int Apply(IntPtr hwnd, IntPtr parameter)
    {
        if (parameter == IntPtr.Zero)
            return 2;
        var command = (CopyData)Marshal.PtrToStructure(parameter, typeof(CopyData));
        if (command.id.ToInt64() != ProtocolId || command.byteCount < 1 || command.byteCount > 8192 || command.data == IntPtr.Zero)
            return 2;
        var bytes = new byte[(int)command.byteCount];
        Marshal.Copy(command.data, bytes, 0, bytes.Length);
        string[] fields = Utf8.GetString(bytes).Split('|');
        if (fields.Length != 15 || fields[0] != "AFC1")
            return 2;

        Rect bounds;
        if (!IsWindowVisible(hwnd) || IsIconic(hwnd) || fields[3] != "0"
            || !IsBackground(hwnd) || int.Parse(fields[1]) != revision || revision == int.MaxValue
            || !GetWindowRect(hwnd, out bounds) || Bounds(bounds) != string.Join("|", fields, 4, 4))
            return 3;

        string verb = fields[8];
        int newX = int.Parse(fields[9]), newY = int.Parse(fields[10]);
        int newEndX = int.Parse(fields[11]), newEndY = int.Parse(fields[12]), newDelta = int.Parse(fields[13]);
        string newText = Utf8.GetString(Convert.FromBase64String(fields[14]));
        switch (verb)
        {
            case "click":
            case "double_click":
            case "scroll":
            case "drag":
                if (!ClientPoint(hwnd, bounds, newX, newY))
                    return 2;
                if ((verb == "drag" || verb == "double_click" || verb == "scroll") && !TileHit(newX, newY))
                    return 2;
                if (verb == "drag" && !ClientPoint(hwnd, bounds, newEndX, newEndY))
                    return 2;
                if (verb == "drag" && newEndX == tileX && newEndY == tileY)
                    return 2;
                if (verb == "scroll" && (newDelta == 0 || newDelta < -1200 || newDelta > 1200 || newDelta % 120 != 0))
                    return 2;
                if (verb == "scroll" && Math.Max(8, Math.Min(50, zoom + newDelta / 30)) == zoom)
                    return 2;
                break;
            case "type":
                if (newText.Length == 0 || newText.Length > 512 || newText.IndexOf('\0') >= 0)
                    return 2;
                break;
            default:
                return 2;
        }

        string guardName = fields[2];
        if (guardName.Length == 0 || guardName.Length > 120)
            return 2;
        IntPtr guard = OpenEvent(Synchronize, false, guardName);
        if (guard == IntPtr.Zero)
            return 4;
        try
        {
            if (!IsBackground(hwnd) || WaitForSingleObject(guard, 0) != 258) // WAIT_TIMEOUT, event still clear
                return 4;
            action = verb;
            switch (verb)
            {
                case "click":
                    markerX = newX;
                    markerY = newY;
                    break;
                case "double_click":
                    alternate = !alternate;
                    break;
                case "drag":
                    tileX = newEndX;
                    tileY = newEndY;
                    break;
                case "scroll":
                    zoom = Math.Max(8, Math.Min(50, zoom + newDelta / 30));
                    break;
                case "type":
                    logicalText = newText;
                    break;
            }
            revision++;
            InvalidateRect(hwnd, IntPtr.Zero, false);
        }
        finally
        {
            CloseHandle(guard);
        }
        return 1;
    }

    private static readonly Color Base = Color.FromArgb(236, 237, 239);
    private static readonly Color Light = Color.FromArgb(248, 249, 250);
    private static readonly Color Shade = Color.FromArgb(137, 145, 158);

    private static double Distance(double x, double y, RectangleF box, double radius)
    {
        double dx = Math.Abs(x - box.X - box.Width / 2) - box.Width / 2 + radius;
        double dy = Math.Abs(y - box.Y - box.Height / 2) - box.Height / 2 + radius;
        double outsideX = Math.Max(dx, 0);
        double outsideY = Math.Max(dy, 0);
        return Math.Sqrt(outsideX * outsideX + outsideY * outsideY) + Math.Min(Math.Max(dx, dy), 0) - radius;
    }

    private static double Coverage(double distance, double softness)
    {
        var t = Math.Max(0, Math.Min(1, .5 - distance / softness));
        return t * t * (3 - 2 * t);
    }

    private static Color Blend(Color first, Color second, double weight)
    {
        return Color.FromArgb(
            (int)Math.Round(first.R + (second.R - first.R) * weight),
            (int)Math.Round(first.G + (second.G - first.G) * weight),
            (int)Math.Round(first.B + (second.B - first.B) * weight));
    }

    private static void Surface(Graphics graphics, RectangleF area, float radius, Color fill, bool recessed)
    {
        const int padding = 20;
        var bounds = Rectangle.Round(RectangleF.Inflate(area, padding, padding));
        using (var bitmap = new Bitmap(bounds.Width, bounds.Height))
        {
            for (int y = 0; y < bitmap.Height; y++)
            for (int x = 0; x < bitmap.Width; x++)
            {
                double px = bounds.Left + x + .5, py = bounds.Top + y + .5;
                double distance = Distance(px, py, area, radius);
                double coverage = Coverage(distance, 1.65);
                double offset = recessed ? 8 : 6;
                double shadow = Coverage(Distance(px - offset, py - offset, area, radius), 24);
                double highlight = Coverage(Distance(px + offset, py + offset, area, radius), 24);
                Color color;
                if (recessed)
                {
                    if (coverage == 0) continue;
                    color = Blend(Base, Shade, (1 - shadow) * coverage * .78);
                    color = Blend(color, Light, (1 - highlight) * coverage);
                }
                else
                {
                    if (shadow == 0 && highlight == 0 && coverage == 0) continue;
                    color = Blend(Base, Color.White, highlight);
                    color = Blend(color, Shade, shadow * .40);
                    color = Blend(color, fill, coverage);
                }
                bitmap.SetPixel(x, y, color);
            }
            graphics.DrawImageUnscaled(bitmap, bounds.Location);
        }
    }

    private static void Draw(IntPtr hwnd)
    {
        Paint paint;
        var hdc = BeginPaint(hwnd, out paint);
        try
        {
            if (hdc == IntPtr.Zero)
                return;
            using (var graphics = Graphics.FromHdc(hdc))
            {
                graphics.Clear(mode == "cover" ? Color.FromArgb(229, 43, 100) : Base);
                if (mode == "cover")
                {
                    // The fiducial distinguishes this exact opaque window from a uniform capture.
                    graphics.FillRectangle(Brushes.White, 8, 8, 8, 8);
                    return;
                }
                graphics.SmoothingMode = SmoothingMode.AntiAlias;
                Surface(graphics, new RectangleF(24, 196, 472, 100), 22, Color.Empty, true);
                using (var heading = new Font("Segoe UI Semibold", 13))
                using (var body = new Font("Segoe UI", 10))
                using (var label = new Font("Segoe UI Semibold", 11))
                using (var trailing = new StringFormat { Alignment = StringAlignment.Far })
                using (var content = new StringFormat { Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.LineLimit })
                using (var ink = new SolidBrush(Color.FromArgb(30, 46, 65)))
                using (var teal = new SolidBrush(Color.FromArgb(12, 111, 116)))
                {
                    graphics.DrawString("AgentFocus Canvas", heading, ink, 24, 22);
                    graphics.DrawString("Drag the tile · Double-click to change color · Scroll to resize", body, ink, 24, 52);
                    graphics.DrawString("Canvas state", label, ink, 40, 211);
                    graphics.DrawString("Revision " + revision, label, teal, new RectangleF(275, 211, 205, 25), trailing);
                    graphics.DrawString(logicalText, body, ink, new RectangleF(40, 247, 440, 35), content);
                }
                Rect bounds;
                if (GetWindowRect(hwnd, out bounds))
                {
                    var tile = new Point { x = bounds.left + tileX, y = bounds.top + tileY };
                    if (ScreenToClient(hwnd, ref tile))
                    {
                        var face = alternate ? Color.FromArgb(173, 106, 58) : Color.FromArgb(15, 121, 128);
                        Surface(graphics, new RectangleF(tile.x - zoom, tile.y - zoom, 2 * zoom, 2 * zoom),
                            Math.Min(16, zoom * .62f), face, false);
                    }
                    var marker = new Point { x = bounds.left + markerX, y = bounds.top + markerY };
                    using (var brush = new SolidBrush(Color.FromArgb(109, 65, 153)))
                    {
                        if (markerX >= 0 && ScreenToClient(hwnd, ref marker))
                            graphics.FillEllipse(brush, marker.x - 7, marker.y - 7, 14, 14);
                    }
                }
            }
        }
        finally
        {
            EndPaint(hwnd, ref paint);
        }
    }
}
