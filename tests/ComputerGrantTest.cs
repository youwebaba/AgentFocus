using System;
using System.IO;

internal static class ComputerGrantTest
{
    private static void Require(bool condition, string reason)
    {
        if (!condition) throw new InvalidOperationException(reason);
    }

    private static int Main(string[] args)
    {
        if (args.Length != 1) return 2;
        string scratch = Path.GetFullPath(args[0]);
        string root = Path.Combine(scratch, "installation");
        string data = Path.Combine(scratch, "local-data");
        Directory.CreateDirectory(Path.Combine(root, "bin"));
        string[] payload = {
            "agentfocus.py", "af_broker.py", "af_computer.py", "af_windows.py", "af_canvas.py", "af_messages.py",
            @"bin\AgentFocusNative.exe", @"bin\CaptureWgc.exe", @"bin\Consent.exe"
        };
        foreach (var file in payload) File.WriteAllText(Path.Combine(root, file), file);
        string client = Path.Combine(scratch, "Client.exe");
        string broker = Path.Combine(scratch, "Broker.exe");
        File.WriteAllText(client, "client");
        File.WriteAllText(broker, "broker");

        using (var writer = ComputerGrantStore.OpenForTest(root, data))
        using (var reader = ComputerGrantStore.OpenForTest(root, data))
        using (var other = ComputerGrantStore.OpenForTest(Path.Combine(scratch, "other-installation"), data))
        {
            string approved = writer.Identity(client, broker);
            Require(!reader.Matches(client, approved), "Fresh installation unexpectedly had a grant.");
            Require(writer.Save(client, approved), "Could not save the DPAPI grant.");
            Require(reader.Matches(client, approved), "Another instance could not read the saved grant.");
            Require(!other.Matches(client, approved), "A different installation reused the grant.");
            string alternate = Path.Combine(scratch, "OtherClient.exe");
            File.Copy(client, alternate);
            Require(!reader.Matches(alternate, reader.Identity(alternate, broker)), "Another client path reused the grant.");
            File.AppendAllText(client, "updated");
            Require(!reader.Matches(client, reader.Identity(client, broker)), "Updated client reused the grant.");
            File.WriteAllText(client, "client");
            File.AppendAllText(broker, "updated");
            Require(!reader.Matches(client, reader.Identity(client, broker)), "Updated broker reused the grant.");
            File.WriteAllText(broker, "broker");
            File.AppendAllText(Path.Combine(root, "af_computer.py"), "updated");
            Require(!reader.Matches(client, reader.Identity(client, broker)), "Updated AgentFocus reused the grant.");
            reader.Forget();
            Require(writer.Stop.WaitOne(0), "Offline revocation did not reach the other instance.");
            Require(!writer.Matches(client, approved), "Offline revocation left the saved grant in place.");
            Require(!writer.Save(client, approved), "A stopped instance saved a new grant.");
        }
        Console.WriteLine("PASS: DPAPI reuse, client and installation binding, and offline revocation.");
        return 0;
    }
}
