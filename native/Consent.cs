using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal sealed class Consent : Form
{
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr window, IntPtr order, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("kernel32.dll")] private static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] private static extern bool GetProcessTimes(IntPtr handle, out long created, out long exited, out long kernel, out long user);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern bool QueryFullProcessImageName(IntPtr handle, int flags, StringBuilder file, ref int length);

    private readonly IntPtr target;
    private readonly uint pid;
    private readonly long created;
    private readonly string app;
    private readonly EventWaitHandle guard;
    private readonly Process parent;
    private readonly Stopwatch elapsed = Stopwatch.StartNew();
    private readonly System.Windows.Forms.Timer watch = new System.Windows.Forms.Timer { Interval = 100 };
    private static readonly Size PanelSize = new Size(476, 403);
    private readonly Label heading;
    private readonly Label timerLabel;
    private readonly Label accessHeading;
    private readonly Label state;
    private readonly Stopwatch activeTime = new Stopwatch();
    private readonly bool visual;
    private readonly bool queued;
    private string lastTimer;
    private readonly Button allow;
    private readonly Button close;
    private bool approved;
    private Control dragSource;
    private Point dragStart, dragOrigin;
#if AF_PREVIEW
    private bool previewFirstShow = true;
#endif

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            var settings = base.CreateParams;
#if AF_PREVIEW
            if (guard == null)
            {
                settings.ExStyle &= ~0x00040000;
                settings.ExStyle |= 0x08000080;
                return settings;
            }
#endif
            settings.ExStyle |= 0x08040000; // WS_EX_NOACTIVATE | WS_EX_APPWINDOW
            return settings;
        }
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == 0x21)
        {
            message.Result = new IntPtr(3); // MA_NOACTIVATE
            return;
        }
#if AF_PREVIEW
        if (guard == null) Neumorphism.PlaceFirstShowAtBottom(ref message, ref previewFirstShow);
#endif
        base.WndProc(ref message);
    }

    private Consent(Dictionary<string, object> request, EventWaitHandle permission, Process broker)
    {
        target = new IntPtr(Convert.ToInt64(request["hwnd"]));
        pid = Convert.ToUInt32(request["pid"]);
        created = Convert.ToInt64(request["created"]);
        app = (string)request["app"];
        guard = permission;
        parent = broker;
        string access;
        string scope = (string)request["scope"];
        queued = scope == "visual_queued" || scope == "visual_imgui";
        visual = scope == "visual_control" || queued;
        switch (scope)
        {
            case "inspect": access = "Read this window’s accessible controls and their values."; break;
            case "capture": access = "Read accessible controls and capture this window."; break;
            case "control": access = "Read controls, capture this window, and operate supported controls."; break;
            case "visual_control":
                access = "Read accessible controls and capture this window.\nClick, drag and type by location. This app may take focus.";
                break;
            case "visual_queued":
                access = "Read controls and capture this window. Queue clicks and drags.\nType by location. This app may take focus.\nQueued actions may run after you revoke access.";
                break;
            case "visual_imgui":
                access = "Read controls and capture. Queue clicks and drags. Type by location.\nDrags add opposite wheel ticks and may scroll. Focus may change.\nQueued actions may run after you revoke access.";
                break;
            default: throw new ArgumentException("Unknown access scope");
        }

        Text = "AgentFocus access";
        AccessibleName = "AgentFocus access";
        Font = new Font("Segoe UI", 10);
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = true;
        DoubleBuffered = true;
        ResizeRedraw = true;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.Manual;
        ClientSize = PanelSize;
        BackColor = Neumorphism.Base;
        var work = Screen.FromHandle(target).WorkingArea;
        if (guard != null)
        {
            Place(work);
            Load += delegate { Place(work); };
        }

        var brand = AddLabel("AgentFocus", 83, 25, 219, 24, 11, Neumorphism.Ink, true);
        state = AddLabel("ACCESS REQUEST", 83, 48, 219, 18, 8.25f, Neumorphism.Muted, true);
        var closePanel = new SoftButton
        {
            Cross = true, AccessibleName = "Close and deny access", TabStop = false,
            Bounds = new Rectangle(412, 19, 44, 44)
        };
        closePanel.Click += delegate { Close(); };
        Controls.Add(closePanel);
        AddHeaderDrag(this, true);
        AddHeaderDrag(brand, false);
        AddHeaderDrag(state, false);
        heading = AddLabel("Allow window access?", 27, 89, 427, 39, 22, Neumorphism.Ink, true);

        var title = (string)request["title"];
        var program = AddLabel(Path.GetFileName(app), 42, 151, 392, 23, 12, Neumorphism.Ink, true);
        program.AccessibleDescription = app;
        var caption = AddLabel(String.IsNullOrWhiteSpace(title) ? "Untitled window" : title,
            42, 176, 392, 20, 10, Neumorphism.Ink);
        caption.AccessibleDescription = caption.Text;
        var fullPath = AddLabel(app, 42, 198, 392, 18, 8.75f, Neumorphism.Muted);
        fullPath.AccessibleName = "Program path";
        fullPath.AccessibleDescription = app;
        AddLabel("PID " + pid + "   ·   HWND " + target.ToInt64(), 42, 222, 392, 20, 8.75f, Neumorphism.Muted);
        var hints = new ToolTip { ShowAlways = true };
        hints.SetToolTip(caption, caption.Text);
        hints.SetToolTip(program, app);
        hints.SetToolTip(fullPath, app);
        hints.SetToolTip(closePanel, "Close and deny access");
        Disposed += delegate { hints.Dispose(); };

        accessHeading = AddLabel(scope == "visual_imgui" ? "Experimental ImGui Win32 control" :
            queued ? "Experimental queued visual control" :
            visual ? "Experimental visual control" : "Requested access",
            28, 269, 300, 24, 10, Neumorphism.Ink, true);
        AddLabel(access, 28, queued ? 288 : 293, 420, queued ? 49 : 40, queued ? 9 : 10, Neumorphism.Muted);
        timerLabel = AddLabel("Expires in 1:00", 28, 357, 199, 21, 9, Neumorphism.Muted);
        timerLabel.AccessibleName = "Permission countdown";

        allow = new SoftButton
        {
            Text = "Allow", AccessibleName = "Allow requested window access", TabStop = false,
            Bounds = new Rectangle(333, 334, 123, 60),
            Tint = Color.FromArgb(210, 239, 231), Ink = Neumorphism.Teal
        };
        close = new SoftButton
        {
            Text = "Deny", AccessibleName = "Deny requested window access", TabStop = false,
            Bounds = new Rectangle(226, 334, 107, 60)
        };
        close.Click += delegate { Close(); };
        Controls.Add(allow);
        Controls.Add(close);

        if (guard == null) return;  // Private render build only. No output or permission handlers.
        allow.Click += delegate
        {
            if (approved) return;
            if (!Valid())
            {
                Close();
                return;
            }
            Console.WriteLine("ALLOW");
            Console.Out.Flush();
            approved = true;
            activeTime.Start();
            closePanel.AccessibleName = "Close and revoke access";
            hints.SetToolTip(closePanel, "Close and revoke access");
            MarkActive();
        };
        watch.Tick += delegate
        {
            if (!Valid() || (!approved && elapsed.Elapsed >= TimeSpan.FromSeconds(60)))
            {
                Close();
                return;
            }
            UpdateTimer(approved ? 300 - activeTime.Elapsed.TotalSeconds : 60 - elapsed.Elapsed.TotalSeconds);
        };
        watch.Start();
    }

    private void AddHeaderDrag(Control area, bool headerOnly)
    {
        area.MouseDown += delegate(object sender, MouseEventArgs mouse)
        {
            if (mouse.Button != MouseButtons.Left || (headerOnly && mouse.Y > 75 * ClientSize.Width / PanelSize.Width))
                return;
            dragStart = area.PointToScreen(mouse.Location);
            dragOrigin = Location;
            dragSource = area;
            area.Capture = true;
        };
        area.MouseMove += delegate(object sender, MouseEventArgs mouse)
        {
            if (dragSource != area || !area.Capture || mouse.Button != MouseButtons.Left) return;
            var current = area.PointToScreen(mouse.Location);
            SetWindowPos(Handle, IntPtr.Zero, dragOrigin.X + current.X - dragStart.X,
                dragOrigin.Y + current.Y - dragStart.Y, 0, 0, 0x0215);  // No size, z-order, activation or owner reorder.
        };
        area.MouseUp += delegate
        {
            if (dragSource != area) return;
            dragSource = null;
            area.Capture = false;
        };
        area.MouseCaptureChanged += delegate
        {
            if (dragSource == area && !area.Capture) dragSource = null;
        };
    }

    private void Place(Rectangle work)
    {
        Location = new Point(Math.Max(work.Left, work.Right - Width - 20), work.Top + 20);
    }

    private Label AddLabel(string text, int left, int top, int width, int height, float size, Color color, bool strong = false)
    {
        var label = Neumorphism.Label(text, new Rectangle(left, top, width, height), size, color, strong);
        Controls.Add(label);
        return label;
    }

    private void MarkActive()
    {
        heading.Text = "Access is active";
        if (!visual) accessHeading.Text = "Current access";
        state.Text = "PERMISSION GRANTED";
        state.ForeColor = Neumorphism.Teal;
        allow.Visible = false;
        close.Width = allow.Right - close.Left;
        close.Text = "Take over and revoke";
        close.AccessibleName = close.Text;
        var revoke = (SoftButton)close;
        revoke.Ink = Neumorphism.Rust;
        revoke.Tint = Color.FromArgb(247, 227, 225);
        revoke.Invalidate();
        UpdateTimer(300);
    }

    private void UpdateTimer(double remaining)
    {
        var seconds = Math.Max(0, (int)Math.Ceiling(remaining));
        string next = "Expires in " + (seconds / 60) + ":" + (seconds % 60).ToString("D2");
        if (next == lastTimer) return;
        lastTimer = next;
        timerLabel.Text = next;
        timerLabel.AccessibleDescription = next;
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (ClientSize.Width < 2 || ClientSize.Height < 2) return;
        float unit = (float)ClientSize.Width / PanelSize.Width;
        using (var path = Neumorphism.Rounded(new RectangleF(0, 0, ClientSize.Width, ClientSize.Height), 22 * unit))
        {
            var old = Region;
            Region = new Region(path);
            if (old != null) old.Dispose();
        }
    }

    protected override void OnPaintBackground(PaintEventArgs e)
    {
        Neumorphism.Background(e.Graphics, ClientRectangle);
        var size = ClientSize;
        float unit = (float)size.Width / PanelSize.Width;
        if (unit <= 0) return;
        Neumorphism.DrawReticle(e.Graphics, Neumorphism.Scale(new RectangleF(28, 24, 46, 46), size, PanelSize));
        Neumorphism.Surface(e.Graphics, Neumorphism.Scale(new RectangleF(28, 139, 420, 113), size, PanelSize),
            15 * unit, true, Neumorphism.InsetFill, unit);
    }

    private bool Valid()
    {
        if (guard.WaitOne(0) || parent.HasExited) return false;
        uint owner;
        if (GetWindowThreadProcessId(target, out owner) == 0 || owner != pid) return false;
        var process = OpenProcess(0x1000, false, pid);
        if (process == IntPtr.Zero) return false;
        try
        {
            long actual, exited, kernel, user;
            if (!GetProcessTimes(process, out actual, out exited, out kernel, out user) || actual != created || exited != 0)
                return false;
            int capacity = 32768;
            var path = new StringBuilder(capacity);
            return QueryFullProcessImageName(process, 0, path, ref capacity)
                && String.Equals(path.ToString(), app, StringComparison.OrdinalIgnoreCase);
        }
        finally { CloseHandle(process); }
    }

    protected override void OnFormClosing(FormClosingEventArgs args)
    {
        if (guard != null) guard.Set();
        watch.Stop();
        watch.Dispose();
        base.OnFormClosing(args);
    }

#if AF_PREVIEW
    internal void PreviewAllowState(bool hover, bool down)
    {
        if (guard == null) ((SoftButton)allow).PreviewState(hover, down);
    }

    internal static Consent Preview(bool active, string scope = "control")
    {
        var data = new Dictionary<string, object>
        {
            {"hwnd", 4287192}, {"pid", 18304}, {"created", 0},
            {"app", @"C:\AgentFocus\Fixtures\Fixture.exe"},
            {"title", "AgentFocus Test Fixture"},
            {"scope", scope}
        };
        var panel = new Consent(data, null, null) { ShowInTaskbar = false };
        if (active) panel.MarkActive();
        return panel;
    }
#endif

    [STAThread]
    private static int Main(string[] switches)
    {
        Console.SetIn(new System.IO.StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false, true)));
        Console.SetOut(new System.IO.StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true });
        if (switches.Length != 0)
        {
            if (switches.Length != 1 || switches[0] != "--forget-computer-access") return 2;
            try
            {
                using (var store = ComputerGrantStore.OpenInstallation()) store.Forget();
                Console.WriteLine("FORGOTTEN");
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error.Message);
                return 1;
            }
        }
        bool approved = false;
        try
        {
            SetProcessDpiAwarenessContext(new IntPtr(-4));
            var line = Console.ReadLine();
            if (String.IsNullOrEmpty(line) || line.Length > 65536) return 1;
            var args = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(line);
            var guard = (string)args["guard"];
            bool computer = String.Equals(args["scope"] as string, "computer", StringComparison.Ordinal);
            if (computer && !ComputerTargets.ValidGuardName(guard)) return 1;
            using (var permission = EventWaitHandle.OpenExisting(guard,
                System.Security.AccessControl.EventWaitHandleRights.Synchronize | System.Security.AccessControl.EventWaitHandleRights.Modify))
            {
                try
                {
                    Application.EnableVisualStyles();
                    using (var broker = Process.GetProcessById(Convert.ToInt32(args["parent"])))
                    {
                        if (computer)
                        {
                            ComputerConsent.Run(args, permission, broker, decision =>
                            {
                                Console.WriteLine(decision);
                                approved = true;
                            });
                        }
                        else
                        {
                            using (var form = new Consent(args, permission, broker))
                            {
                                if (!form.Valid()) return 1;
                                Application.Run(form);
                                approved = form.approved;
                            }
                        }
                    }
                }
                finally { permission.Set(); }
            }
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
        finally
        {
            if (!approved)
            {
                Console.WriteLine("DENY");
                Console.Out.Flush();
            }
        }
    }
}
