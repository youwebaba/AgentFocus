using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Threading;
using System.Windows.Forms;

internal sealed class ComputerConsent : Form
{
    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(IntPtr window, IntPtr order, int x, int y, int width, int height, uint flags);

    private enum State { Pending, Confirm, Active }
    private static readonly Size Design = new Size(620, 523);
    private static readonly Color TealFill = Color.FromArgb(210, 239, 231);
    private static readonly Color RustFill = Color.FromArgb(247, 227, 225);
    private readonly Connection session;
    private readonly Stopwatch elapsed = Stopwatch.StartNew();
    private readonly System.Windows.Forms.Timer watch;
    private readonly Label stage, heading, explanation, detailsHeading, details, caution, persistence, countdown;
    private readonly Label[] rows = new Label[4];
    private readonly SoftButton close, deny, once, always, back, save, stop;
    private readonly ToolTip hints = new ToolTip { ShowAlways = true };
    private readonly string path, saveUnavailable;
    private State state;
    private bool remembered, automaticClose;
    private double recheckAt;
    private Control dragSource;
    private Point dragStart, dragOrigin;
    private bool placeFirstShowAtBottom;

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            var settings = base.CreateParams;
#if AF_PREVIEW
            if (session == null)
            {
                settings.ExStyle = (settings.ExStyle & ~0x00040000) | 0x08000080;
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
        Neumorphism.PlaceFirstShowAtBottom(ref message, ref placeFirstShowAtBottom);
        base.WndProc(ref message);
    }

    private ComputerConsent(Connection session, string launcherPath, string unavailable)
    {
        this.session = session;
        path = launcherPath;
        saveUnavailable = unavailable;
        Text = "AgentFocus Computer Access";
        AccessibleName = Text;
        Font = new Font("Segoe UI", 10);
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = session != null;
        DoubleBuffered = true;
        ResizeRedraw = true;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.Manual;
        ClientSize = Design;
        BackColor = Neumorphism.Base;

        if (session != null)
        {
            var work = Screen.PrimaryScreen.WorkingArea;
            Place(work);
            Load += delegate { Place(work); };
        }

        var brand = Label("AgentFocus", 83, 25, 361, 24, 11, Neumorphism.Ink, true);
        stage = Label("COMPUTER ACCESS REQUEST", 83, 48, 361, 18, 8.25f, Neumorphism.Muted, true);
        close = Button("", 551, 19, 44, 44, Neumorphism.Base, Neumorphism.Ink);
        close.Cross = true;
        SetCloseLabel("Close and deny Computer Access");
        close.Click += delegate { Close(); };
        AddDrag(this, true);
        AddDrag(brand, false);
        AddDrag(stage, false);

        heading = Label("", 31, 89, 557, 41, 23, Neumorphism.Ink, true);
        explanation = Label("", 33, 134, 554, 37, 11, Neumorphism.Muted);
        Label("Launching client", 48, 182, 524, 19, 8.75f, Neumorphism.Muted, true);
        var launcher = Label(path == null ? "Unverified client" : Path.GetFileName(path),
            48, 204, 524, 22, 12, Neumorphism.Ink, true);
        var fullPath = Label(path ?? "Windows could not verify the executable path.", 48, 230, 524, 29, 8.75f, Neumorphism.Muted);
        fullPath.AccessibleName = "Launching client executable path";
        fullPath.AccessibleDescription = fullPath.Text;
        launcher.AccessibleDescription = fullPath.Text;
        hints.SetToolTip(launcher, fullPath.Text);
        hints.SetToolTip(fullPath, fullPath.Text);

        detailsHeading = Label("", 33, 284, 550, 22, 10, Neumorphism.Ink, true);
        details = Label("", 33, 309, 550, 52, 10, Neumorphism.Muted);
        caution = Label("", 33, 366, 550, 63, 10, Neumorphism.Muted);
        persistence = Label("", 33, 433, 550, 29, 9, Neumorphism.Muted);
        countdown = Label("", 33, 483, 145, 24, 9, Neumorphism.Muted);
        countdown.AccessibleName = "Permission countdown";
        for (int i = 0; i < rows.Length; i++)
            rows[i] = Label("", 49, 328 + i * 23, 523, 21, 9.5f, Neumorphism.Ink);

        deny = Button("Deny", 179, 465, 104, 53, Neumorphism.Base, Neumorphism.Ink);
        once = Button("Allow once", 286, 465, 143, 53, TealFill, Neumorphism.Teal);
        always = Button("Always allow", 432, 465, 169, 53, Neumorphism.Base, Neumorphism.Ink);
        back = Button("Back", 323, 465, 105, 53, Neumorphism.Base, Neumorphism.Ink);
        save = Button("Save and allow", 432, 465, 169, 53, TealFill, Neumorphism.Teal);
        stop = Button("Stop all and revoke", 380, 462, 221, 56, RustFill, Neumorphism.Rust);
        stop.Click += delegate { Close(); };
        deny.Click += delegate { Close(); };
        back.Click += delegate { ShowPending(); };
        if (session != null)
        {
            once.Click += delegate { Approve(false); };
            always.Click += delegate { ShowConfirmation(); };
            save.Click += delegate { Approve(true); };
            watch = new System.Windows.Forms.Timer { Interval = 100 };
            watch.Tick += delegate { CheckConnection(); };
        }
        Disposed += delegate { hints.Dispose(); if (watch != null) watch.Dispose(); };
        ShowPending();
    }

    private void ShowPending()
    {
        state = State.Pending;
        stage.Text = "COMPUTER ACCESS REQUEST";
        heading.Text = "Allow Computer Access?";
        explanation.Text = "This client can operate eligible background apps, now and later.";
        detailsHeading.Text = "What this client can do";
        details.Text = "Read accessible controls, take window screenshots, and click, drag or type in eligible apps. AgentFocus stops control when an app comes to the foreground.";
        caution.Text = "Apps may still take focus. Queued inputs may run after revocation. ImGui drags send two opposite wheel inputs that can trigger scrolling or other actions.";
        persistence.Text = saveUnavailable == null
            ? "Allow once lasts until this connection ends."
            : saveUnavailable + " You can allow this connection once.";
        SetControls();
        UpdateCountdown();
    }

    private void ShowConfirmation()
    {
        state = State.Confirm;
        stage.Text = "SAVE COMPUTER ACCESS";
        heading.Text = "Save Computer Access?";
        explanation.Text = "Eligible background apps can be accessed on future connections from this client.";
        detailsHeading.Text = "Where the choice is saved";
        details.Text = "Windows saves your choice for this Windows user, this AgentFocus installation, and this client executable.";
        caution.Text = "Access covers reading controls, screenshots, clicking, dragging and typing. Apps can take focus and queued inputs can run after you revoke access.";
        persistence.Text = "To remove this choice, use Stop all and revoke in an active panel.";
        SetControls();
        UpdateCountdown();
    }

    private void ShowActive(bool saved)
    {
        state = State.Active;
        remembered = saved;
        stage.Text = "COMPUTER ACCESS IS ACTIVE";
        stage.ForeColor = Neumorphism.Teal;
        heading.Text = "Computer Access is on";
        explanation.Text = saved ? "Saved for this client on this Windows account." : "Allowed for this connection.";
        detailsHeading.Text = "Active targets";
        persistence.Text = "Stop all clears saved access for this installation. Queued inputs may still run.";
        SetCloseLabel("Close and revoke Computer Access");
        SetControls();
        UpdateTargets(new string[0]);
    }

    private void SetControls()
    {
        bool pending = state == State.Pending;
        bool active = state == State.Active;
        deny.Visible = once.Visible = pending;
        always.Visible = pending && saveUnavailable == null;
        back.Visible = save.Visible = state == State.Confirm;
        stop.Visible = active;
        details.Visible = caution.Visible = countdown.Visible = !active;
        foreach (var row in rows) row.Visible = active;
        Invalidate();
    }

    private void UpdateCountdown()
    {
        var seconds = Math.Max(0, 60 - (int)elapsed.Elapsed.TotalSeconds);
        string text = "Expires in " + (seconds / 60) + ":" + (seconds % 60).ToString("D2");
        if (countdown.Text != text) countdown.Text = countdown.AccessibleDescription = text;
    }

    private void UpdateTargets(string[] targets)
    {
        for (int i = 0; i < rows.Length; i++)
        {
            string text = i < targets.Length ? targets[i] : i == 0 ? "No active targets" : "";
            if (rows[i].Text != text) rows[i].Text = text;
        }
    }

    private void Approve(bool savePermission)
    {
        if (state == State.Active || !Connected() || elapsed.Elapsed.TotalSeconds >= 60)
        {
            CloseAutomatically();
            return;
        }
        if (savePermission)
        {
            if (state != State.Confirm || saveUnavailable != null) return;
            try
            {
                if (session.Store.Identity(path, session.BrokerPath) != session.Identity)
                {
                    persistence.Text = "The installation or client changed. Go back to allow once.";
                    return;
                }
                if (!Connected() || elapsed.Elapsed.TotalSeconds >= 60 ||
                    !session.Store.Save(path, session.Identity))
                {
                    CloseAutomatically();
                    return;
                }
            }
            catch (Exception error)
            {
                if (!(error is IOException || error is UnauthorizedAccessException ||
                    error is CryptographicException || error is TimeoutException)) throw;
                persistence.Text = "Windows could not save this choice. Go back to allow once.";
                return;
            }
        }
        if (!Connected())
        {
            CloseAutomatically();
            return;
        }
        ShowActive(savePermission);
        session.Decision(savePermission ? "ALWAYS" : "ALLOW");
    }

    private bool Connected()
    {
        return !session.Guard.WaitOne(0) && !session.Store.Stop.WaitOne(0) &&
            !session.Broker.HasExited && session.Client.Alive;
    }

    private void CheckConnection()
    {
        if (!Connected() || (state != State.Active && elapsed.Elapsed.TotalSeconds >= 60))
        {
            CloseAutomatically();
            return;
        }
        if (state != State.Active) UpdateCountdown();
        else
        {
            // The stop event is checked immediately. Also detect a saved grant deleted outside the panel.
            if (remembered && elapsed.Elapsed.TotalSeconds >= recheckAt)
            {
                recheckAt = elapsed.Elapsed.TotalSeconds + 0.5;
                if (!session.Store.Matches(path, session.Identity))
                {
                    CloseAutomatically();
                    return;
                }
            }
            UpdateTargets(session.Targets.Captions());
        }
    }

    private void CloseAutomatically()
    {
        automaticClose = true;
        Close();
    }

    protected override void OnFormClosing(FormClosingEventArgs args)
    {
        if (session != null)
        {
            bool forget = state == State.Active && !automaticClose && args.CloseReason == CloseReason.UserClosing;
            session.Targets.Dispose(); // Global guard first, then current target guards.
            watch.Stop();
            if (forget)
            {
                try { session.Store.Forget(); }
                catch (Exception error)
                {
                    if (!(error is IOException || error is UnauthorizedAccessException || error is TimeoutException)) throw;
                    stage.Text = "COMPUTER ACCESS STOPPED";
                    stage.ForeColor = Neumorphism.Rust;
                    heading.Text = "Computer Access stopped";
                    persistence.Text = "The saved choice could not be removed. Select Retry to try again.";
                    stop.Text = stop.AccessibleName = "Retry";
                    UpdateTargets(new string[0]);
                    args.Cancel = true;
                }
            }
        }
        base.OnFormClosing(args);
    }

    private void SetCloseLabel(string text)
    {
        close.AccessibleName = text;
        hints.SetToolTip(close, text);
    }

    private void Place(Rectangle work)
    {
        Location = new Point(Math.Max(work.Left, work.Right - Width - 20), work.Top + 20);
    }

    private void AddDrag(Control area, bool headerOnly)
    {
        area.MouseDown += delegate(object sender, MouseEventArgs mouse)
        {
            if (mouse.Button != MouseButtons.Left || (headerOnly && mouse.Y > 76 * ClientSize.Width / Design.Width))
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
                dragOrigin.Y + current.Y - dragStart.Y, 0, 0, 0x0215);
        };
        area.MouseUp += delegate
        {
            if (dragSource != area) return;
            dragSource = null;
            area.Capture = false;
        };
        area.MouseCaptureChanged += delegate { if (!area.Capture && dragSource == area) dragSource = null; };
    }

    private Label Label(string text, int x, int y, int width, int height, float points, Color color, bool strong = false)
    {
        var label = Neumorphism.Label(text, new Rectangle(x, y, width, height), points, color, strong);
        Controls.Add(label);
        return label;
    }

    private SoftButton Button(string text, int x, int y, int width, int height, Color tint, Color ink)
    {
        var button = new SoftButton
        {
            Text = text, AccessibleName = text, TabStop = false,
            Bounds = new Rectangle(x, y, width, height), Tint = tint, Ink = ink
        };
        Controls.Add(button);
        return button;
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (ClientSize.Width < 2 || ClientSize.Height < 2) return;
        float unit = (float)ClientSize.Width / Design.Width;
        using (var shape = Neumorphism.Rounded(new RectangleF(0, 0, ClientSize.Width, ClientSize.Height), 22 * unit))
        {
            var old = Region;
            Region = new Region(shape);
            if (old != null) old.Dispose();
        }
    }

    protected override void OnPaintBackground(PaintEventArgs e)
    {
        Neumorphism.Background(e.Graphics, ClientRectangle);
        var size = ClientSize;
        float unit = (float)size.Width / Design.Width;
        if (unit <= 0) return;
        Neumorphism.DrawReticle(e.Graphics, Neumorphism.Scale(new RectangleF(28, 24, 46, 46), size, Design));
        Neumorphism.Surface(e.Graphics, Neumorphism.Scale(new RectangleF(32, 173, 556, 96), size, Design),
            15 * unit, true, Neumorphism.InsetFill, unit);
        if (state == State.Active)
            Neumorphism.Surface(e.Graphics, Neumorphism.Scale(new RectangleF(32, 318, 556, 105), size, Design),
                15 * unit, true, Neumorphism.InsetFill, unit);
    }

    internal static void Run(Dictionary<string, object> args, EventWaitHandle guard, Process broker, Action<string> decision)
    {
        using (var store = ComputerGrantStore.OpenInstallation())
        using (var client = ComputerClient.Identify(broker, Convert.ToInt32(args["client_pid"]), store.Root))
        using (var targets = new ComputerTargets(guard, (string)args["guard"]))
        {
            string identity = null, brokerPath = null;
            string unavailable = client.SaveUnavailable;
            if (unavailable == null)
            {
                try
                {
                    brokerPath = ComputerClient.ImagePath(broker);
                    identity = store.Identity(client.Path, brokerPath);
                }
                catch (Exception error)
                {
                    if (!(error is IOException || error is UnauthorizedAccessException ||
                        error is System.ComponentModel.Win32Exception || error is CryptographicException)) throw;
                    unavailable = "Windows could not verify this installation for saved access.";
                }
            }
            var session = new Connection
            {
                Store = store, Client = client, Targets = targets, Guard = guard, Broker = broker,
                BrokerPath = brokerPath, Identity = identity, Decision = decision
            };
            using (var form = new ComputerConsent(session, client.Path, unavailable))
            {
                if (!form.Connected()) return;
                bool reuse = identity != null && store.Matches(client.Path, identity);
                if (reuse)
                {
                    form.placeFirstShowAtBottom = true;
                    form.ShowActive(true);
                }
                form.Shown += delegate
                {
                    if (!form.Connected() || (reuse && !store.Matches(client.Path, identity)))
                    {
                        form.CloseAutomatically();
                        return;
                    }
                    if (reuse) decision("ALWAYS");
                    form.watch.Start();
                };
                Application.Run(form);
            }
        }
    }

    private sealed class Connection
    {
        internal ComputerGrantStore Store;
        internal ComputerClient Client;
        internal ComputerTargets Targets;
        internal EventWaitHandle Guard;
        internal Process Broker;
        internal string BrokerPath, Identity;
        internal Action<string> Decision;
    }

#if AF_PREVIEW
    internal static ComputerConsent Preview(string variant)
    {
        bool generic = variant == "once-only";
        var form = new ComputerConsent(null, generic ? @"C:\Program Files\nodejs\node.exe" : @"C:\Program Files\Codex\Codex.exe",
            generic ? "Windows can identify this launcher, but not the script it runs." : null);
        form.placeFirstShowAtBottom = true;
        if (variant == "confirm") form.ShowConfirmation();
        if (variant == "active" || variant == "active-once")
        {
            form.ShowActive(variant == "active");
            if (variant == "active")
                form.UpdateTargets(new[] { "Fixture.exe    ·    PID 18304    ·    HWND 4287192",
                    "CanvasFixture.exe    ·    PID 20788    ·    HWND 5379210",
                    "AnotherTool.exe    ·    PID 3320    ·    HWND 2829157",
                    "ExampleApp.exe    ·    PID 8380    ·    HWND 4739168" });
        }
        return form;
    }
#endif
}
