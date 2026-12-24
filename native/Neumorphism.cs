using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Drawing.Drawing2D;
using System.Windows.Forms;

internal static class Neumorphism
{
    internal static readonly Color Base = Color.FromArgb(236, 237, 239);
    internal static readonly Color Ink = Color.FromArgb(32, 48, 65);
    internal static readonly Color Muted = Color.FromArgb(70, 87, 106);
    internal static readonly Color Teal = Color.FromArgb(16, 98, 92);
    internal static readonly Color Rust = Color.FromArgb(128, 53, 46);

    internal static GraphicsPath Rounded(RectangleF box, float radius)
    {
        var path = new GraphicsPath();
        float d = Math.Min(radius * 2, Math.Min(box.Width, box.Height));
        path.AddArc(box.Left, box.Top, d, d, 180, 90);
        path.AddArc(box.Right - d, box.Top, d, d, 270, 90);
        path.AddArc(box.Right - d, box.Bottom - d, d, d, 0, 90);
        path.AddArc(box.Left, box.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    internal static readonly Color InsetFill = Color.FromArgb(230, 231, 233);
    private static readonly Color Shade = Color.FromArgb(123, 132, 145);
    private static readonly Color Light = Color.White;
    private static readonly Dictionary<Tuple<int, int, float, bool, int, float>, Bitmap> Surfaces =
        new Dictionary<Tuple<int, int, float, bool, int, float>, Bitmap>();

    [StructLayout(LayoutKind.Sequential)]
    private struct WindowPosition
    {
        internal IntPtr Window, InsertAfter;
        internal int X, Y, Width, Height;
        internal uint Flags;
    }

    internal static void PlaceFirstShowAtBottom(ref Message message, ref bool pending)
    {
        if (!pending || message.Msg != 0x0046 || message.LParam == IntPtr.Zero) return;
        var position = (WindowPosition)Marshal.PtrToStructure(message.LParam, typeof(WindowPosition));
        if ((position.Flags & 0x0040) == 0) return;  // SWP_SHOWWINDOW
        position.InsertAfter = new IntPtr(1);         // HWND_BOTTOM
        position.Flags = (position.Flags & ~0x0004u) | 0x0210u;  // Allow z-order; no activation or owner reorder.
        Marshal.StructureToPtr(position, message.LParam, false);
        pending = false;
    }

    internal static void Background(Graphics graphics, Rectangle bounds)
    {
        if (bounds.Width <= 0 || bounds.Height <= 0) return;
        using (var light = new LinearGradientBrush(bounds, Color.FromArgb(242, 242, 244),
                   Color.FromArgb(231, 233, 236), 38f))
            graphics.FillRectangle(light, bounds);
    }

    internal static void Surface(Graphics graphics, RectangleF box, float radius, bool inset, Color tint, float unit)
    {
        int width = Math.Max(1, (int)Math.Round(box.Width)), height = Math.Max(1, (int)Math.Round(box.Height));
        unit = Math.Max(0.5f, unit);
        var key = Tuple.Create(width, height, radius, inset, tint.ToArgb(), unit);
        Bitmap image;
        if (!Surfaces.TryGetValue(key, out image))
        {
            if (Surfaces.Count >= 32)
            {
                foreach (var old in Surfaces.Values) old.Dispose();
                Surfaces.Clear();
            }
            image = RenderSurface(width, height, radius, inset, tint, unit);
            Surfaces.Add(key, image);
        }
        int pad = (int)Math.Ceiling(15 * unit);
        graphics.DrawImageUnscaled(image, (int)Math.Round(box.Left) - pad, (int)Math.Round(box.Top) - pad);
    }

    private static Bitmap RenderSurface(int width, int height, float radius, bool inset, Color tint, float unit)
    {
        int pad = (int)Math.Ceiling(15 * unit);
        int columns = width + pad * 2, rows = height + pad * 2;
        var pixels = new int[columns * rows];
        radius = Math.Min(radius, Math.Min(width, height) / 2f);
        double offset = (inset ? 4.3 : 3.8) * unit;
        double contact = (inset ? 3.9 : 2.85) * unit;
        double ambient = 5.0 * unit;
        var brightFace = Blend(tint, Light, .62);
        var darkFace = Blend(tint, Shade, .07);
        for (int row = 0; row < rows; row++)
        {
            double y = row - pad + .5 - height / 2d;
            for (int column = 0; column < columns; column++)
            {
                double x = column - pad + .5 - width / 2d;
                double d = Distance(x, y, width, height, radius);
                if (d > 15 * unit) continue;
                double lower = Distance(x - offset, y - offset, width, height, radius);
                double upper = Distance(x + offset, y + offset, width, height, radius);
                double a = 0, r = 0, g = 0, b = 0;
                double coverage = Math.Max(0, Math.Min(1, .5 - d));
                if (inset)
                {
                    // Paint lighting inside the field. Its central plateau matches the native text edit.
                    var color = Blend(tint, Shade, .41 * Feather(-lower, contact));
                    color = Blend(color, Light, .88 * Feather(-upper, contact));
                    Composite(color, coverage, ref a, ref r, ref g, ref b);
                }
                else
                {
                    Composite(Light, .22 * Feather(upper, ambient) + .70 * Feather(upper, contact),
                        ref a, ref r, ref g, ref b);
                    Composite(Shade, .15 * Feather(lower, ambient) + .41 * Feather(lower, contact),
                        ref a, ref r, ref g, ref b);
                    var face = Blend(brightFace, darkFace, Math.Max(0, Math.Min(1, (x + y) / (width + height) + .5)));
                    Composite(face, coverage, ref a, ref r, ref g, ref b);
                }
                pixels[row * columns + column] = ((int)Math.Round(a * 255) << 24) |
                    ((int)Math.Round(r) << 16) | ((int)Math.Round(g) << 8) | (int)Math.Round(b);
            }
        }
        var bitmap = new Bitmap(columns, rows, PixelFormat.Format32bppPArgb);
        var data = bitmap.LockBits(new Rectangle(0, 0, columns, rows), ImageLockMode.WriteOnly, bitmap.PixelFormat);
        try
        {
            for (int row = 0; row < rows; row++)
                Marshal.Copy(pixels, row * columns, IntPtr.Add(data.Scan0, row * data.Stride), columns);
        }
        finally { bitmap.UnlockBits(data); }
        return bitmap;
    }

    private static double Distance(double x, double y, int width, int height, float radius)
    {
        double dx = Math.Abs(x) - width / 2d + radius, dy = Math.Abs(y) - height / 2d + radius;
        double u = Math.Max(0, dx), v = Math.Max(0, dy);
        return Math.Sqrt(u * u + v * v) + Math.Min(0, Math.Max(dx, dy)) - radius;
    }

    private static double Feather(double distance, double sigma)
    {
        double t = Math.Max(0, distance) / sigma;
        return Math.Max(0, Math.Exp(-.5 * t * t) - .004);
    }

    private static Color Blend(Color a, Color b, double weight)
    {
        return Color.FromArgb((int)Math.Round(a.R + (b.R - a.R) * weight),
            (int)Math.Round(a.G + (b.G - a.G) * weight), (int)Math.Round(a.B + (b.B - a.B) * weight));
    }

    private static void Composite(Color color, double opacity, ref double a, ref double r, ref double g, ref double b)
    {
        double remainder = 1 - opacity;
        a = opacity + a * remainder;
        r = color.R * opacity + r * remainder;
        g = color.G * opacity + g * remainder;
        b = color.B * opacity + b * remainder;
    }

    internal static RectangleF Scale(RectangleF rectangle, Size actual, Size design)
    {
        float x = (float)actual.Width / design.Width;
        float y = (float)actual.Height / design.Height;
        return new RectangleF(rectangle.X * x, rectangle.Y * y, rectangle.Width * x, rectangle.Height * y);
    }

    internal static Label Label(string text, Rectangle bounds, float points, Color color, bool strong = false)
    {
        var label = new Label
        {
            Text = text, Bounds = bounds, BackColor = Color.Transparent,
            ForeColor = color, UseMnemonic = false, AutoEllipsis = true,
            Font = new Font("Segoe UI", points, strong ? FontStyle.Bold : FontStyle.Regular)
        };
        label.Disposed += delegate { label.Font.Dispose(); };
        return label;
    }

    internal static void DrawReticle(Graphics g, RectangleF box)
    {
        float unit = box.Width / 46;
        Surface(g, box, 13 * unit, false, Color.FromArgb(221, 241, 237), unit);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var state = g.Save();
        g.TranslateTransform(box.X, box.Y);
        g.ScaleTransform(unit, unit);
        using (var pen = new Pen(Teal, 2.1f))
        using (var brush = new SolidBrush(Teal))
        {
            pen.StartCap = pen.EndCap = LineCap.Round;
            g.DrawLines(pen, new[] {new Point(13, 19), new Point(13, 13), new Point(19, 13)});
            g.DrawLines(pen, new[] {new Point(27, 13), new Point(33, 13), new Point(33, 19)});
            g.DrawLines(pen, new[] {new Point(13, 27), new Point(13, 33), new Point(19, 33)});
            g.DrawLines(pen, new[] {new Point(27, 33), new Point(33, 33), new Point(33, 27)});
            g.FillEllipse(brush, 20.1f, 20.1f, 5.8f, 5.8f);
        }
        g.Restore(state);
    }
}

internal sealed class SoftButton : Button
{
    internal Color Tint = Neumorphism.Base;
    internal Color Ink = Neumorphism.Ink;
    internal bool Cross;
    private bool hovered;
    private bool pressed;

    internal SoftButton()
    {
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        BackColor = Neumorphism.Base;
        Cursor = Cursors.Hand;
        UseVisualStyleBackColor = false;
        SetStyle(ControlStyles.UserPaint | ControlStyles.Opaque | ControlStyles.AllPaintingInWmPaint |
            ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
    }

    protected override void OnMouseEnter(EventArgs e) { hovered = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { hovered = pressed = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnMouseDown(MouseEventArgs e) { pressed = e.Button == MouseButtons.Left; Invalidate(); base.OnMouseDown(e); }
    protected override void OnMouseUp(MouseEventArgs e) { pressed = false; Invalidate(); base.OnMouseUp(e); }
    protected override void OnMouseCaptureChanged(EventArgs e) { pressed = false; Invalidate(); base.OnMouseCaptureChanged(e); }

#if AF_PREVIEW
    internal void PreviewState(bool hover, bool down)
    {
        hovered = hover;
        pressed = down;
        Invalidate();
    }
#endif

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        // Initialize every pixel of the native child buffer. A transparent HWND can
        // leave unpainted pixels in the real compositor, even when DrawToBitmap succeeds.
        g.Clear(BackColor);
        if (Parent != null)
        {
            var background = g.Save();
            g.TranslateTransform(-Left, -Top);
            Neumorphism.Background(g, Parent.ClientRectangle);
            g.Restore(background);
        }
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float unit = g.DpiX / 96f;
        float margin = (Cross ? 10 : 13) * unit;
        var box = new RectangleF(margin, margin, Width - 2 * margin, Height - 2 * margin);
        var tint = hovered || Focused ? ControlPaint.Light(Tint, .26f) : Tint;
        if (pressed) tint = ControlPaint.Dark(Tint, .025f);
        Neumorphism.Surface(g, box, (Cross ? 9 : 13) * unit, pressed, tint, Cross ? unit * .76f : unit);
        var ink = Enabled ? Ink : Neumorphism.Muted;
        if (Cross)
        {
            float centerX = Width / 2f, centerY = Height / 2f, arm = 4.5f * unit;
            using (var pen = new Pen(ink, 1.55f * unit))
            {
                pen.StartCap = pen.EndCap = LineCap.Round;
                g.DrawLine(pen, centerX - arm, centerY - arm, centerX + arm, centerY + arm);
                g.DrawLine(pen, centerX - arm, centerY + arm, centerX + arm, centerY - arm);
            }
        }
        else TextRenderer.DrawText(g, Text, Font, Rectangle.Round(box), ink,
            TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine |
            TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }
}
