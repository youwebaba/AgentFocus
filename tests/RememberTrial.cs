using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

internal static class RememberTrial
{
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();

    private sealed class TrialFailure : Exception
    {
        internal TrialFailure(string message) : base(message) { }
    }

    private sealed class Connection : IDisposable
    {
        private readonly Process server;
        private int sequence;

        internal Connection(string python, string installation)
        {
            server = Process.Start(new ProcessStartInfo(python, "-E -B \"" +
                Path.Combine(installation, "agentfocus.py") + "\"")
            {
                WorkingDirectory = installation,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            });
            server.BeginErrorReadLine();
        }

        internal void Initialize()
        {
            var result = Request("initialize", "{\"protocolVersion\":\"2024-11-05\",\"capabilities\":{}," +
                "\"clientInfo\":{\"name\":\"AgentFocusPermissionTest\",\"version\":\"1\"}}", 5000);
            Require((string)Object(result, "serverInfo")["name"] == "AgentFocus", "Unexpected MCP server identity.");
            Send("{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}");
        }

        internal Dictionary<string, object> Access(int timeout)
        {
            return Tool("computer_access", timeout);
        }

        internal Dictionary<string, object> Status() { return Tool("status", 6000); }

        internal Dictionary<string, object> Detach() { return Tool("detach", 7500); }

        private Dictionary<string, object> Tool(string name, int timeout)
        {
            var result = Request("tools/call", "{\"name\":\"" + name + "\",\"arguments\":{}}", timeout);
            if (Flag(result, "isError")) throw new TrialFailure("MCP denied or closed the " + name + " request.");
            return Object(result, "structuredContent");
        }

        private void Send(string line)
        {
            server.StandardInput.WriteLine(line);
            server.StandardInput.Flush();
        }

        private Dictionary<string, object> Request(string method, string parameters, int timeout)
        {
            int id = ++sequence;
            Send("{\"jsonrpc\":\"2.0\",\"id\":" + id + ",\"method\":\"" + method + "\",\"params\":" + parameters + "}");
            var pending = server.StandardOutput.ReadLineAsync();
            Require(pending.Wait(timeout), "Timed out waiting for MCP " + method + ".");
            var line = pending.Result;
            Require(!String.IsNullOrEmpty(line), "The AgentFocus MCP process closed the connection.");
            var reply = Json.Deserialize<Dictionary<string, object>>(line);
            Require(reply != null && reply.ContainsKey("id") && Equals(reply["id"], id) &&
                !reply.ContainsKey("error"), "The AgentFocus MCP response did not match the request.");
            return Object(reply, "result");
        }

        public void Dispose()
        {
            using (server)
            {
                try { server.StandardInput.Close(); }
                catch (IOException) { }
                if (server.WaitForExit(8500)) return;
                try { server.Kill(); }
                catch (InvalidOperationException) { if (!server.HasExited) throw; }
                Require(server.WaitForExit(3000), "The isolated MCP process did not exit.");
                throw new TrialFailure("The isolated MCP process required forced termination.");
            }
        }
    }

    private sealed class IsolatedGrant
    {
        private readonly string directory;
        private readonly string grant;
        private readonly string consent;

        internal IsolatedGrant(string installation, string client)
        {
            string localData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            Require(Path.IsPathRooted(localData), "Windows LocalApplicationData is unavailable.");
            // Match the production installation namespace and client filename without reading any grant contents.
            using (var user = WindowsIdentity.GetCurrent())
            {
                string installationId = Digest("AgentFocus.ComputerAccess.1\n" + user.User.Value + "\n" +
                    installation.ToUpperInvariant());
                directory = Path.Combine(localData, "AgentFocus", "ComputerAccess", installationId);
            }
            grant = Path.Combine(directory, Digest(client.ToUpperInvariant()) + ".grant");
            consent = Path.Combine(installation, "bin", "Consent.exe");
            Require(!SafePathExists(directory, true), "The trial's isolated permission directory already exists.");
        }

        internal bool Saved()
        {
            if (!SafePathExists(directory, true)) return false;
            foreach (string path in Directory.EnumerateFileSystemEntries(directory))
            {
                Require(String.Equals(path, grant, StringComparison.OrdinalIgnoreCase),
                    "Unexpected files in the isolated permission directory.");
            }
            return SafePathExists(grant, false);
        }

        internal void Forget()
        {
            Require(Saved() && SafePathExists(consent, false), "The isolated grant or consent executable was missing.");
            using (var process = Process.Start(new ProcessStartInfo(consent, "--forget-computer-access")
            {
                WorkingDirectory = Path.GetDirectoryName(consent),
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            }))
            {
                process.BeginErrorReadLine();
                var output = process.StandardOutput.ReadToEndAsync();
                if (!process.WaitForExit(7000))
                {
                    process.Kill();
                    process.WaitForExit(3000);
                    throw new TrialFailure("Offline revoke did not finish.");
                }
                Require(output.Wait(1000) && output.Result.Trim() == "FORGOTTEN" && process.ExitCode == 0,
                    "The isolated Consent.exe could not revoke the saved grant.");
            }
            Require(!Saved(), "Offline revoke left the exact trial grant on disk.");
        }

        internal void Clean()
        {
            if (Saved()) Forget();
            if (SafePathExists(directory, true)) Directory.Delete(directory);
        }
    }

    private static bool SafePathExists(string path, bool directory)
    {
        string parent = Path.GetDirectoryName(path);
        if (parent != null && !SafePathExists(parent, true)) return false;
        FileAttributes attributes;
        try { attributes = File.GetAttributes(path); }
        catch (FileNotFoundException) { return false; }
        catch (DirectoryNotFoundException) { return false; }
        Require((attributes & FileAttributes.ReparsePoint) == 0 &&
            ((attributes & FileAttributes.Directory) != 0) == directory,
            "A trial path has unexpected attributes or crosses a reparse point.");
        return true;
    }

    private static string Digest(string value)
    {
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(value))).Replace("-", "").ToLowerInvariant();
    }

    private static Dictionary<string, object> Object(Dictionary<string, object> data, string key)
    {
        object value;
        Require(data.TryGetValue(key, out value) && value is Dictionary<string, object>, "Unexpected MCP response shape.");
        return (Dictionary<string, object>)value;
    }

    private static bool Flag(Dictionary<string, object> data, string key)
    {
        object value;
        return data.TryGetValue(key, out value) && Equals(value, true);
    }

    private static void Require(bool condition, string reason)
    {
        if (!condition) throw new TrialFailure(reason);
    }

    private static string Remembered(Dictionary<string, object> data)
    {
        var targets = data["targets"] as IList;
        Require(Equals(data["attached"], false) && targets != null && targets.Count == 0 &&
            Flag(data, "computer_access") && Flag(data, "remembered"),
            "Consent did not grant remembered Computer Access with zero targets.");
        string id = data["access_id"] as string;
        Require(!String.IsNullOrEmpty(id), "The server did not return a Computer Access ID.");
        return id;
    }

    private static bool Disconnected(Dictionary<string, object> data)
    {
        return Equals(data["attached"], false) && !Flag(data, "computer_access") && !data.ContainsKey("access_id");
    }

    private static void RunTrial(string python, string root, IsolatedGrant saved, Dictionary<string, object> summary)
    {
        string firstId;
        using (var first = new Connection(python, root))
        {
            first.Initialize();
            Require(Disconnected(first.Status()), "The fresh MCP connection was already attached.");
            Console.WriteLine("In AgentFocus Computer Access for AgentFocusPermissionTest.exe, select Always allow, then Save and allow.");
            firstId = Remembered(first.Access(65000));
            Require(Remembered(first.Status()) == firstId && saved.Saved(), "The first grant was not confirmed on disk and by status.");
            summary["saved_by_human"] = true;
            Require(Disconnected(first.Detach()) && Disconnected(first.Status()), "Detach left the original connection active.");
        }
        Require(saved.Saved(), "The first disconnect did not preserve the grant.");
        summary["detach_preserved_grant"] = true;
        Console.WriteLine("Saved access survived detach. Testing a fresh connection. Please leave the panel untouched.");
        using (var second = new Connection(python, root))
        {
            second.Initialize();
            Require(Disconnected(second.Status()), "The second connection was unexpectedly active before requesting access.");
            var time = Stopwatch.StartNew();
            string secondId = Remembered(second.Access(8000));
            summary["reconnect_ms"] = time.ElapsedMilliseconds;
            Require(firstId != secondId && Remembered(second.Status()) == secondId,
                "The fresh MCP process did not report a different, active Computer Access ID.");
            summary["reused_with_new_connection_id"] = true;
            Console.WriteLine("The fresh connection reused saved access. Revoking it through the isolated Consent.exe.");
            saved.Forget();
            var deadline = Stopwatch.StartNew();
            while (!Disconnected(second.Status()))
            {
                Require(deadline.ElapsedMilliseconds < 5000, "Offline revoke did not end the active trial connection.");
                Thread.Sleep(100);
            }
            Require(!saved.Saved(), "Offline revoke did not remove the trial's saved grant.");
            summary["offline_revoked_file_and_connection"] = true;
        }
    }

    private static int Main(string[] args)
    {
        if (args.Length != 2 || (args[1] != "--preflight" && args[1] != "--attended")) return 2;
        var summary = new Dictionary<string, object>();
        var root = Path.GetDirectoryName(typeof(RememberTrial).Assembly.Location);
        bool preflight = args[1] == "--preflight";
        IsolatedGrant saved = null;
        string failure = null;
        try
        {
            using (var self = Process.GetCurrentProcess())
            {
                string client = self.MainModule.FileName;
                Require(String.Equals(Path.Combine(root, "AgentFocusPermissionTest.exe"), client, StringComparison.OrdinalIgnoreCase) &&
                    Path.GetFileName(root).StartsWith("remember-", StringComparison.Ordinal) &&
                    Path.GetFileName(Path.GetDirectoryName(root)) == "build" && SafePathExists(client, false),
                    "The named trial client must run from its isolated build directory.");
                Require(Path.IsPathRooted(args[0]) && Path.GetFileName(args[0]) == "python.exe" && File.Exists(args[0]),
                    "The trial requires the absolute path to Python 3.14.");
                saved = new IsolatedGrant(root, client);
            }
            if (preflight)
            {
                var sample = Json.Deserialize<Dictionary<string, object>>(
                    "{\"attached\":false,\"targets\":[],\"computer_access\":true,\"remembered\":true,\"access_id\":\"sample\"}");
                Require(Remembered(sample) == "sample", "The permission response parser failed its validation.");
                using (var connection = new Connection(args[0], root))
                {
                    connection.Initialize();
                    Require(Disconnected(connection.Status()), "The trial broker was not idle.");
                }
                Console.WriteLine("PASS: isolated MCP process initialized and reported idle. No consent requested.");
            }
            else RunTrial(args[0], root, saved, summary);
        }
        catch (Exception error)
        {
            failure = error is TrialFailure ? error.Message : "Trial failed (" + error.GetType().Name + ").";
        }
        finally
        {
            try
            {
                if (saved != null && !preflight) saved.Clean();
                summary["isolated_grant_cleanup"] = saved != null;
            }
            catch (Exception error)
            {
                summary["isolated_grant_cleanup"] = false;
                string problem = "Isolated permission cleanup failed (" + error.GetType().Name + ").";
                failure = failure == null ? problem : failure + " " + problem;
            }
        }
        summary["passed"] = failure == null;
        if (failure != null) summary["failure"] = failure;
        Console.WriteLine("RESULT " + Json.Serialize(summary));
        return failure == null ? 0 : 1;
    }
}
