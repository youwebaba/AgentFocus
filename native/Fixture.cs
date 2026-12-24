using System;
using System.Drawing;
using System.Windows.Forms;

public sealed class TestForm : Form
{
    private bool firstShow = true;
    private static readonly Size DesignSize = new Size(420, 244);

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            var settings = base.CreateParams;
            settings.ExStyle |= 0x08000080; // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            return settings;
        }
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == 0x21)
        {
            message.Result = new IntPtr(3);
            return;
        }
        Neumorphism.PlaceFirstShowAtBottom(ref message, ref firstShow);
        base.WndProc(ref message);
    }

    public TestForm()
    {
        Text = "AgentFocus Test Fixture";
        AccessibleName = Text;
        StartPosition = FormStartPosition.Manual;
        Location = new Point(80, 100);
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        BackColor = Neumorphism.Base;
        Font = new Font("Segoe UI", 10);
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        DoubleBuffered = true;
        ResizeRedraw = true;
        ClientSize = DesignSize;

        Controls.Add(Neumorphism.Label("AgentFocus Test Fixture", new Rectangle(74, 25, 276, 32), 14, Neumorphism.Ink, true));
        Controls.Add(Neumorphism.Label("Input value", new Rectangle(29, 80, 349, 21), 9.25f, Neumorphism.Muted, true));

        var box = new TextBox
        {
            Name = "FixtureInput", AccessibleName = "Fixture input",
            Bounds = new Rectangle(43, 117, 330, 22), Text = "original",
            BorderStyle = BorderStyle.None, BackColor = Neumorphism.InsetFill, ForeColor = Neumorphism.Ink
        };
        var button = new SoftButton
        {
            Name = "FixtureButton", AccessibleName = "Apply fixture",
            Bounds = new Rectangle(19, 162, 118, 61), Text = "Apply",
            Tint = Color.FromArgb(210, 239, 231), Ink = Neumorphism.Teal
        };
        var label = Neumorphism.Label("Not applied", new Rectangle(148, 183, 234, 27), 11, Neumorphism.Ink);
        var close = new SoftButton
        {
            Cross = true, AccessibleName = "Close test fixture", TabStop = false,
            Bounds = new Rectangle(364, 17, 42, 42)
        };
        close.Click += delegate { Close(); };
        button.Click += delegate { label.Text = "Applied: " + box.Text; };
        Controls.Add(box);
        Controls.Add(button);
        Controls.Add(label);
        Controls.Add(close);
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (ClientSize.Width < 2 || ClientSize.Height < 2) return;
        float unit = (float)ClientSize.Width / DesignSize.Width;
        using (var shape = Neumorphism.Rounded(new RectangleF(0, 0, ClientSize.Width, ClientSize.Height), 20 * unit))
        {
            var previous = Region;
            Region = new Region(shape);
            if (previous != null) previous.Dispose();
        }
    }

    protected override void OnPaintBackground(PaintEventArgs e)
    {
        Neumorphism.Background(e.Graphics, ClientRectangle);
        float unit = (float)ClientSize.Width / DesignSize.Width;
        if (unit <= 0) return;
        Neumorphism.DrawReticle(e.Graphics, Neumorphism.Scale(new RectangleF(28, 23, 35, 35), ClientSize, DesignSize));
        Neumorphism.Surface(e.Graphics, Neumorphism.Scale(new RectangleF(28, 104, 364, 43), ClientSize, DesignSize),
            10 * unit, true, Neumorphism.InsetFill, unit);
    }

    [STAThread]
    public static void Main()
    {
        Application.EnableVisualStyles();
        Application.Run(new TestForm());
    }
}
