using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

internal sealed class ComputerTargets : IDisposable
{
    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);

    private static readonly Regex GuardName = new Regex(@"\ALocal\\AgentFocus\.Guard\.[a-f0-9]{48}\z",
        RegexOptions.CultureInvariant);
    private readonly EventWaitHandle globalGuard;
    private readonly string globalName;
    private readonly object sync = new object();
    private List<Target> current = new List<Target>();
    private bool stopped;

    private sealed class Target
    {
        internal string Caption;
        internal EventWaitHandle Guard;
    }

    internal static bool ValidGuardName(string name) { return name != null && GuardName.IsMatch(name); }

    internal ComputerTargets(EventWaitHandle globalGuard, string globalName)
    {
        this.globalGuard = globalGuard;
        this.globalName = globalName;
        var reader = new Thread(Read) { IsBackground = true, Name = "Computer Access targets" };
        reader.Start();
    }

    internal string[] Captions()
    {
        lock (sync)
        {
            var captions = new List<string>(current.Count);
            foreach (var item in current)
                if (!item.Guard.WaitOne(0)) captions.Add(item.Caption);
            return captions.ToArray();
        }
    }

    private void Read()
    {
        try
        {
            var parser = new JavaScriptSerializer { MaxJsonLength = 8192, RecursionLimit = 8 };
            for (string line = ReadLine(Console.In); line != null; line = ReadLine(Console.In))
            {
                var message = parser.Deserialize<Dictionary<string, object>>(line);
                var targets = message["targets"] as System.Collections.IList;
                if (targets == null || message.Count != 1 || targets.Count > 4)
                    throw new FormatException("Invalid Computer Access target update.");

                var next = new List<Target>();
                try
                {
                    var names = new HashSet<string>(StringComparer.Ordinal);
                    foreach (Dictionary<string, object> data in targets)
                    {
                        var name = (string)data["guard"];
                        if (!ValidGuardName(name) || name == globalName || !names.Add(name))
                            throw new FormatException("Invalid Computer Access target guard.");
                        var target = Open(data, name);
                        if (target != null) next.Add(target);
                    }
                    lock (sync)
                    {
                        if (stopped) return;
                        Release(current, false);
                        current = next;
                        next = null;
                    }
                }
                finally
                {
                    if (next != null) Release(next, true);
                }
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("Computer Access target updates ended: " + error.GetType().Name);
        }
        finally { Dispose(); }
    }

    private static string ReadLine(TextReader input)
    {
        var line = new StringBuilder();
        for (int read = input.Read(); read != -1; read = input.Read())
        {
            if (read == '\n') return line.ToString().TrimEnd('\r');
            if (line.Length == 8192) throw new IOException("Computer Access target update exceeds its size limit.");
            line.Append((char)read);
        }
        return null;
    }

    private static Target Open(Dictionary<string, object> data, string name)
    {
        uint owner;
        if (data.Count != 4 || !(data["pid"] is int) ||
            !(data["hwnd"] is long || data["hwnd"] is int) || !(data["app"] is string))
            throw new FormatException("Invalid Computer Access target.");
        int pid = (int)data["pid"];
        long hwnd = Convert.ToInt64(data["hwnd"]);
        if (pid <= 0 || hwnd <= 0) throw new FormatException("Invalid Computer Access target.");
        if (GetWindowThreadProcessId(new IntPtr(hwnd), out owner) == 0 || pid != owner) return null;
        EventWaitHandle guard = null;
        try
        {
            guard = EventWaitHandle.OpenExisting(name, EventWaitHandleRights.Synchronize | EventWaitHandleRights.Modify);
            if (guard.WaitOne(0)) return null;
            string app;
            try
            {
                using (var process = Process.GetProcessById(pid))
                    app = Path.GetFileName(ComputerClient.ImagePath(process));
            }
            catch (Exception error)
            {
                if (!(error is ArgumentException || error is InvalidOperationException ||
                    error is System.ComponentModel.Win32Exception)) throw;
                app = "Unknown program";
            }
            if (GetWindowThreadProcessId(new IntPtr(hwnd), out owner) == 0 || pid != owner) return null;
            var target = new Target { Caption = app + "    ·    PID " + pid + "    ·    HWND " + hwnd, Guard = guard };
            guard = null;
            return target;
        }
        catch (WaitHandleCannotBeOpenedException) { return null; }
        finally { if (guard != null) guard.Dispose(); }
    }

    private static void Release(List<Target> targets, bool signal)
    {
        foreach (var target in targets)
        {
            if (signal) target.Guard.Set();
            target.Guard.Dispose();
        }
        targets.Clear();
    }

    public void Dispose()
    {
        lock (sync)
        {
            if (stopped) return;
            stopped = true;
            globalGuard.Set();
            Release(current, true);
        }
    }
}
