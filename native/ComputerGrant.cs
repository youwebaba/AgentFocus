using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;

internal sealed class ComputerClient : IDisposable
{
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool Process32First(IntPtr snapshot, ref ProcessEntry entry);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool Process32Next(IntPtr snapshot, ref ProcessEntry entry);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder path, ref int length);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct ProcessEntry
    {
        internal uint Size, Usage, Pid;
        internal UIntPtr DefaultHeap;
        internal uint Module, Threads, Parent;
        internal int Priority;
        internal uint Flags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] internal string Image;
    }

    private readonly Process process;
    internal readonly string Path;
    internal readonly string SaveUnavailable;

    private ComputerClient(Process process, string path, string saveUnavailable)
    {
        this.process = process;
        Path = path;
        SaveUnavailable = saveUnavailable;
    }

    internal bool Alive { get { return process == null || !process.HasExited; } }

    internal static ComputerClient Identify(Process broker, int requestedClient, string root)
    {
        using (var self = Process.GetCurrentProcess())
        {
            if (ParentOf(self.Id) != broker.Id || broker.HasExited || broker.SessionId != self.SessionId ||
                broker.StartTime > self.StartTime)
                throw new InvalidOperationException("The requesting AgentFocus process could not be verified.");
        }

        Process client = null;
        string path = null;
        try
        {
            var child = broker;
            int parent = ParentOf(child.Id);
            if (parent != requestedClient || parent <= 0 || parent == child.Id)
                return new ComputerClient(null, null, "Windows could not verify the launching client.");

            // A Windows venv redirector is part of the installation, not the MCP client.
            while (true)
            {
                var candidate = Process.GetProcessById(parent);
                try
                {
                    if (candidate.HasExited || candidate.StartTime > child.StartTime || candidate.SessionId != broker.SessionId)
                        throw new InvalidOperationException("The launching client is unavailable.");
                    path = ImagePath(candidate);
                }
                catch
                {
                    candidate.Dispose();
                    throw;
                }
                if (client != null) client.Dispose();
                client = candidate;
                if (child != broker || !IsVenvRedirector(path, ImagePath(broker), root)) break;
                child = client;
                parent = ParentOf(child.Id);
                if (parent <= 0 || parent == child.Id) throw new InvalidOperationException("The launching client is unavailable.");
            }

            var reason = IsGenericLauncher(path)
                ? "Windows can identify this launcher, but not the script it runs."
                : null;
            var verified = new ComputerClient(client, path, reason);
            client = null;
            return verified;
        }
        catch (Exception error)
        {
            if (!(error is ArgumentException || error is InvalidOperationException ||
                error is System.ComponentModel.Win32Exception || error is IOException || error is UnauthorizedAccessException))
                throw;
            return new ComputerClient(null, path, "Windows could not verify the launching client.");
        }
        finally { if (client != null) client.Dispose(); }
    }

    private static bool IsVenvRedirector(string candidate, string broker, string root)
    {
        var name = System.IO.Path.GetFileName(candidate);
        return (name.Equals("python.exe", StringComparison.OrdinalIgnoreCase) ||
            name.Equals("pythonw.exe", StringComparison.OrdinalIgnoreCase)) &&
            SamePath(candidate, System.IO.Path.Combine(root, @".venv\Scripts", name)) &&
            name.Equals(System.IO.Path.GetFileName(broker), StringComparison.OrdinalIgnoreCase) &&
            !SamePath(broker, candidate);
    }

    private static bool SamePath(string first, string second)
    {
        return String.Equals(first, second, StringComparison.OrdinalIgnoreCase);
    }

    private static bool IsGenericLauncher(string path)
    {
        return IsGenericName(System.IO.Path.GetFileName(path)) ||
            IsGenericName(FileVersionInfo.GetVersionInfo(path).OriginalFilename);
    }

    private static bool IsGenericName(string name)
    {
        if (String.IsNullOrEmpty(name)) return false;
        name = System.IO.Path.GetFileNameWithoutExtension(name).ToLowerInvariant();
        return name.StartsWith("python", StringComparison.Ordinal) || name.StartsWith("pypy", StringComparison.Ordinal) ||
            name == "py" || name == "pyw" || name == "node" || name == "nodejs" ||
            name == "cmd" || name == "powershell" || name == "pwsh" || name == "wscript" ||
            name == "cscript" || name == "mshta" || name == "rundll32" || name == "regsvr32" ||
            name == "dotnet" || name == "java" || name == "javaw" || name == "ruby" ||
            name == "perl" || name == "php" || name == "deno" || name == "bun" ||
            name == "bash" || name == "sh" || name == "zsh" || name == "wsl" || name == "busybox" ||
            name == "electron" || name == "msiexec" || name == "msbuild" || name == "uv" || name == "uvx" ||
            name == "npm" || name == "npx" || name == "corepack" || name == "env" ||
            name.StartsWith("autohotkey", StringComparison.Ordinal);
    }

    internal static string ImagePath(Process process)
    {
        var handle = OpenProcess(0x1000, false, (uint)process.Id); // PROCESS_QUERY_LIMITED_INFORMATION
        if (handle == IntPtr.Zero) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            int length = 32768;
            var path = new StringBuilder(length);
            if (!QueryFullProcessImageName(handle, 0, path, ref length))
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            return path.ToString();
        }
        finally { CloseHandle(handle); }
    }

    private static int ParentOf(int pid)
    {
        var snapshot = CreateToolhelp32Snapshot(2, 0); // TH32CS_SNAPPROCESS
        if (snapshot == new IntPtr(-1)) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            var entry = new ProcessEntry { Size = (uint)Marshal.SizeOf(typeof(ProcessEntry)) };
            for (bool more = Process32First(snapshot, ref entry); more; more = Process32Next(snapshot, ref entry))
                if (entry.Pid == (uint)pid) return (int)entry.Parent;
            return 0;
        }
        finally { CloseHandle(snapshot); }
    }

    public void Dispose() { if (process != null) process.Dispose(); }
}

internal sealed class ComputerGrantStore : IDisposable
{
    private static readonly string[] Payload = {
        "agentfocus.py", "af_broker.py", "af_computer.py", "af_windows.py", "af_canvas.py", "af_messages.py",
        @"bin\AgentFocusNative.exe", @"bin\CaptureWgc.exe", @"bin\Consent.exe"
    };
    private readonly string directory;
    private readonly byte[] entropy;
    private readonly Mutex update;
    internal readonly EventWaitHandle Stop;
    internal readonly string Root;

    internal static ComputerGrantStore OpenInstallation()
    {
        return new ComputerGrantStore(
            Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..")),
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData));
    }

#if AF_GRANT_TEST
    internal static ComputerGrantStore OpenForTest(string root, string data) { return new ComputerGrantStore(root, data); }
#endif

    private ComputerGrantStore(string root, string localData)
    {
        if (String.IsNullOrWhiteSpace(localData) || !Path.IsPathRooted(localData))
            throw new InvalidOperationException("This Windows user's local application data is unavailable.");
        Root = root;
        string sid;
        using (var user = WindowsIdentity.GetCurrent()) sid = user.User.Value;
        entropy = Encoding.UTF8.GetBytes("AgentFocus.ComputerAccess.1\n" + sid + "\n" + root.ToUpperInvariant());
        string id = Digest(entropy);
        directory = Path.Combine(localData, "AgentFocus", "ComputerAccess", id);
        Stop = new EventWaitHandle(false, EventResetMode.ManualReset, @"Local\AgentFocus.ComputerStop." + id);
        try { update = new Mutex(false, @"Local\AgentFocus.ComputerGrant." + id); }
        catch { Stop.Dispose(); throw; }
    }

    internal string Identity(string client, string broker)
    {
        var identity = new StringBuilder(client.ToUpperInvariant()).Append('\n').Append(HashFile(client));
        identity.Append('\n').Append(broker.ToUpperInvariant()).Append('\n').Append(HashFile(broker));
        foreach (var name in Payload)
            identity.Append('\n').Append(name).Append(' ').Append(HashFile(Path.Combine(Root, name)));
        return Digest(Encoding.UTF8.GetBytes(identity.ToString()));
    }

    internal bool Matches(string client, string identity)
    {
        try
        {
            var path = GrantPath(client);
            using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete))
            {
                long length = file.Length;
                if (length <= 0 || length > 4096) return false;
                using (var reader = new BinaryReader(file))
                {
                    var encrypted = reader.ReadBytes((int)length);
                    if (encrypted.Length != length) return false;
                    var plaintext = ProtectedData.Unprotect(encrypted, entropy, DataProtectionScope.CurrentUser);
                    return String.Equals(Encoding.UTF8.GetString(plaintext), identity, StringComparison.Ordinal);
                }
            }
        }
        catch (Exception error)
        {
            if (!(error is IOException || error is UnauthorizedAccessException ||
                error is CryptographicException || error is ArgumentException)) throw;
            return false;
        }
    }

    internal bool Save(string client, string identity)
    {
        Enter();
        try
        {
            if (Stop.WaitOne(0)) return false;
            if (Matches(client, identity)) return true;
            Directory.CreateDirectory(directory);
            var destination = GrantPath(client);
            var temporary = Path.Combine(directory, Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                var plaintext = Encoding.UTF8.GetBytes(identity);
                var encrypted = ProtectedData.Protect(plaintext, entropy, DataProtectionScope.CurrentUser);
                using (var file = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    file.Write(encrypted, 0, encrypted.Length);
                    file.Flush(true);
                }
                if (File.Exists(destination)) File.Replace(temporary, destination, null);
                else File.Move(temporary, destination);
            }
            finally { if (File.Exists(temporary)) File.Delete(temporary); }
            return true;
        }
        finally { update.ReleaseMutex(); }
    }

    internal void Forget()
    {
        Stop.Set();
        Enter();
        try
        {
            if (!Directory.Exists(directory)) return;
            foreach (string grant in Directory.GetFiles(directory, "*.grant")) File.Delete(grant);
        }
        finally { update.ReleaseMutex(); }
    }

    private void Enter()
    {
        try
        {
            if (!update.WaitOne(TimeSpan.FromSeconds(3)))
                throw new TimeoutException("Another Computer Access permission update is in progress.");
        }
        catch (AbandonedMutexException) { }
    }

    private string GrantPath(string client)
    {
        return Path.Combine(directory, Digest(Encoding.UTF8.GetBytes(client.ToUpperInvariant())) + ".grant");
    }

    private static string HashFile(string path)
    {
        using (var file = File.OpenRead(path))
        using (var sha = SHA256.Create()) return Hex(sha.ComputeHash(file));
    }

    private static string Digest(byte[] bytes)
    {
        using (var sha = SHA256.Create()) return Hex(sha.ComputeHash(bytes));
    }

    private static string Hex(byte[] bytes) { return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant(); }

    public void Dispose()
    {
        update.Dispose();
        Stop.Dispose();
    }
}
