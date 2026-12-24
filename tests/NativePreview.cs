using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

internal static class NativePreview
{
    [DllImport("dwmapi.dll")] private static extern int DwmFlush();
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr window, uint relationship);
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("kernel32.dll")] private static extern bool GetProcessTimes(IntPtr handle, out long created,
        out long exited, out long kernel, out long user);

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length != 2) return 2;
        try
        {
            SetProcessDpiAwarenessContext(new IntPtr(-4));
            Application.EnableVisualStyles();
            var output = Path.GetFullPath(args[1]);
            Directory.CreateDirectory(output);
            using (var pending = Consent.Preview(false))
            {
                ShowBehind(pending);
                Capture(pending, args[0], output, "consent-pending-wgc");
                pending.PreviewAllowState(true, false);
                Capture(pending, args[0], output, "consent-hover-wgc");
                pending.PreviewAllowState(true, true);
                Capture(pending, args[0], output, "consent-pressed-wgc");
            }
            using (var active = Consent.Preview(true))
            {
                ShowBehind(active);
                Capture(active, args[0], output, "consent-active-wgc");
            }
            using (var visual = Consent.Preview(false, "visual_control"))
            {
                ShowBehind(visual);
                Capture(visual, args[0], output, "consent-visual-control-wgc");
            }
            using (var queued = Consent.Preview(false, "visual_queued"))
            {
                ShowBehind(queued);
                Capture(queued, args[0], output, "consent-visual-queued-wgc");
            }
            using (var imgui = Consent.Preview(false, "visual_imgui"))
            {
                ShowBehind(imgui);
                Capture(imgui, args[0], output, "consent-visual-imgui-wgc");
            }
            using (var fixture = new TestForm())
            {
                ShowBehind(fixture);
                Capture(fixture, args[0], output, "native-fixture-wgc");
            }
            foreach (string variant in new[] { "pending", "confirm", "once-only", "active", "active-once" })
            {
                using (var computer = ComputerConsent.Preview(variant))
                {
                    ShowBehind(computer);
                    Capture(computer, args[0], output, "computer-access-" + variant + "-wgc");
                }
            }
            Console.WriteLine("PASS: real composition preserved light button margins in all 13 synthetic preview captures.");
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }

    private static void ShowBehind(Form view)
    {
        var desktop = Screen.PrimaryScreen.WorkingArea;
        view.Location = new Point(desktop.Left + 28, desktop.Top + 40);
        view.Show();
        view.Refresh();
        Application.DoEvents();
        RequireBackground(view);
        var current = GetForegroundWindow();
        var above = GetWindow(view.Handle, 3);  // GW_HWNDPREV
        for (int remaining = 2048; remaining > 0 && above != IntPtr.Zero; remaining--)
        {
            if (above == current) return;
            above = GetWindow(above, 3);
        }
        throw new InvalidOperationException("The private preview was not placed behind the foreground window.");
    }

    private static void RequireBackground(Form view)
    {
        if (!view.Visible || view.IsDisposed || GetForegroundWindow() == view.Handle)
            throw new InvalidOperationException("The inert preview was closed or entered the foreground.");
    }

    private static void Capture(Form view, string helper, string output, string name)
    {
        RequireBackground(view);
        view.Refresh();
        Application.DoEvents();
        if (DwmFlush() != 0) throw new InvalidOperationException("The desktop compositor is unavailable.");
        var temporary = Path.Combine(Path.GetTempPath(), "AgentFocus-preview-" + Guid.NewGuid().ToString("N") + ".bmp");
        // This event permits only WGC capture of the same inert preview process.
        string captureEvent = @"Local\AgentFocus.PreviewCapture." + Guid.NewGuid().ToString("N");
        using (var guard = new EventWaitHandle(false, EventResetMode.ManualReset, captureEvent))
        using (var self = Process.GetCurrentProcess())
        {
            try
            {
                long created, exited, kernel, user;
                if (!GetProcessTimes(self.Handle, out created, out exited, out kernel, out user))
                    throw new InvalidOperationException("Preview process identity unavailable.");
                string arguments = String.Format(CultureInfo.InvariantCulture, "{0} {1} \"{2}\" {3} \"{4}\"",
                    view.Handle.ToInt64(), self.Id, temporary, created, captureEvent);
                var settings = new ProcessStartInfo(Path.GetFullPath(helper), arguments)
                {
                    UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardOutput = true, RedirectStandardError = true
                };
                using (var capture = Process.Start(settings))
                {
                    try
                    {
                        var timeout = Stopwatch.StartNew();
                        while (!capture.WaitForExit(25))
                        {
                            Application.DoEvents();
                            RequireBackground(view);
                            if (timeout.ElapsedMilliseconds >= 8000)
                                throw new TimeoutException("Window Graphics Capture did not finish.");
                        }
                        if (capture.ExitCode != 0)
                            throw new InvalidOperationException("Preview capture failed: " + capture.StandardError.ReadToEnd());
                    }
                    finally
                    {
                        if (!capture.HasExited) { guard.Set(); capture.Kill(); capture.WaitForExit(2000); }
                    }
                }
                using (var frame = new Bitmap(temporary))
                {
                    if (frame.Size != view.ClientSize)
                        throw new InvalidOperationException("Unexpected borderless preview frame dimensions.");
                    foreach (Control child in view.Controls)
                    {
                        var button = child as SoftButton;
                        if (button == null || !button.Visible) continue;
                        // The reported compositor defect makes pixels outside the lit face black.
                        AssertLight(frame, button.Left + 2, button.Top + 2, name);
                        AssertLight(frame, button.Right - 3, button.Top + 2, name);
                        AssertLight(frame, button.Left + 2, button.Bottom - 3, name);
                        AssertLight(frame, button.Right - 3, button.Bottom - 3, name);
                    }
                    frame.Save(Path.Combine(output, name + ".png"), ImageFormat.Png);
                }
            }
            finally
            {
                guard.Set();
                if (File.Exists(temporary)) File.Delete(temporary);
            }
        }
    }

    private static void AssertLight(Bitmap frame, int x, int y, string name)
    {
        var pixel = frame.GetPixel(x, y);
        if (Math.Min(pixel.R, Math.Min(pixel.G, pixel.B)) < 165)
            throw new InvalidOperationException("Dark native button margin visible in " + name);
    }
}
