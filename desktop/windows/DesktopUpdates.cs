using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

internal sealed class DesktopRelease
{
    internal readonly string Version;
    internal readonly string ReceiptHash;

    private DesktopRelease(string version, string receiptHash)
    {
        Version = version;
        ReceiptHash = receiptHash;
    }

    internal static DesktopRelease Parse(string text)
    {
        var values = text.Split(' ');
        return values.Length == 2 && IsHex(values[0], 40) && IsHex(values[1], 64)
            ? new DesktopRelease(values[0], values[1]) : null;
    }

    internal string Identity { get { return Version + " " + ReceiptHash; } }

    internal static bool IsHex(string value, int length)
    {
        if (value.Length != length) return false;
        foreach (var digit in value)
            if ((digit < '0' || digit > '9') && (digit < 'a' || digit > 'f')) return false;
        return true;
    }
}

internal static class DesktopUpdates
{
    private const string DistributionName = "Content Factory";
    private const string ExecutableName = "Content Factory.exe";
    private const string ActiveName = "active-release.txt";
    internal const string ActivationArgument = "--activate-update";

    // Order is shared with CHECKED_FILES in factory/desktop_updates.py.
    private static readonly string[] CheckedFiles = {
        ExecutableName, "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
        "WebView2Loader.dll", "payload.zip", "START.html"
    };

    internal static string ApplicationDirectory(string profile)
    {
        var version = VersionDirectory(profile, PayloadIdentity.BuildSha);
        return IsCurrentDistribution(Path.Combine(version, DistributionName))
            ? Path.Combine(version, "app") : Path.Combine(profile, "app");
    }

    private static string VersionDirectory(string profile, string version)
    {
        return Path.Combine(profile, "updates", version);
    }

    internal static bool IsCurrentDistribution(string distribution)
    {
        return String.Equals(AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar),
            distribution, StringComparison.OrdinalIgnoreCase);
    }

    internal static bool IsCurrentDistribution(string profile, DesktopRelease release)
    {
        return IsCurrentDistribution(Path.Combine(VersionDirectory(profile, release.Version), DistributionName));
    }

    private static string EventName(Guid session)
    {
        return "Local\\ContentFactory-Update-" + session.ToString("D");
    }

    internal static EventWaitHandle OpenActivation(Guid session)
    {
        return EventWaitHandle.OpenExisting(EventName(session));
    }

    internal static DesktopRelease Active(string profile)
    {
        try
        {
            var updates = Path.Combine(profile, "updates");
            CheckDirectory(updates);
            string value;
            using (var source = InstallFiles.OpenRegular(Path.Combine(updates, ActiveName)))
                value = ReadAscii(source, 106);
            return value.EndsWith("\n", StringComparison.Ordinal)
                ? DesktopRelease.Parse(value.Substring(0, value.Length - 1)) : null;
        }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
        catch (LaunchFailure) { return null; }
    }

    internal static void Activate(string profile, DesktopRelease release)
    {
        var updates = Path.Combine(profile, "updates");
        CheckDirectory(updates);
        var temporary = Path.Combine(updates, ".active-" + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            using (var target = new FileStream(InstallFiles.FileSystemPath(temporary), FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                var contents = Encoding.ASCII.GetBytes(release.Identity + "\n");
                target.Write(contents, 0, contents.Length);
                target.Flush(true);
            }
            InstallFiles.Commit(temporary, Path.Combine(updates, ActiveName));
        }
        finally { InstallFiles.DiscardStagedFile(temporary); }
    }

    internal static bool TrySwitch(string profile, DesktopRelease release, int port, Mutex instance, ref bool acquired)
    {
        var files = new List<FileStream>();
        Process child = null;
        var confirmed = false;
        try
        {
            var directory = OpenVerifiedRelease(profile, release, files);
            var session = Guid.NewGuid();
            using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, EventName(session)))
            {
                var arguments = ActivationArgument + " " + session.ToString("D") + " " +
                    port.ToString(CultureInfo.InvariantCulture) + " " + release.ReceiptHash;
                var start = new ProcessStartInfo(Path.Combine(directory, ExecutableName), arguments)
                {UseShellExecute = false, WorkingDirectory = directory};
                child = Process.Start(start);
                if (child == null) return false;
                instance.ReleaseMutex();
                acquired = false;
                var deadline = Stopwatch.StartNew();
                while (deadline.Elapsed < TimeSpan.FromMinutes(22))
                {
                    if (ready.WaitOne(200))
                    {
                        confirmed = true;
                        return true;
                    }
                    if (child.HasExited) break;
                }
            }
        }
        catch (IOException) { }
        catch (LaunchFailure) { }
        catch (UnauthorizedAccessException) { }
        catch (System.ComponentModel.Win32Exception) { }
        finally
        {
            foreach (var file in files) file.Dispose();
            if (child != null)
            {
                using (child)
                {
                    if (!confirmed)
                    {
                        try { if (!child.HasExited) child.Kill(); }
                        catch (InvalidOperationException) { }
                        catch (System.ComponentModel.Win32Exception) { }
                        child.WaitForExit(5000);
                    }
                }
            }
            if (!confirmed && !acquired) acquired = Acquire(instance, 3000);
        }
        return false;
    }

    internal static bool Acquire(Mutex instance, int waitMilliseconds)
    {
        try { return instance.WaitOne(waitMilliseconds); }
        catch (AbandonedMutexException) { return true; }
    }

    private static string OpenVerifiedRelease(string profile, DesktopRelease release, List<FileStream> files)
    {
        var root = VersionDirectory(profile, release.Version);
        var distribution = Path.Combine(root, DistributionName);
        CheckDirectory(distribution);
        // Prevent extra adjacent DLLs or launcher configuration from affecting startup.
        var expected = new HashSet<string>(CheckedFiles, StringComparer.Ordinal) {"LICENSE", "licenses"};
        foreach (var entry in Directory.EnumerateFileSystemEntries(InstallFiles.FileSystemPath(distribution)))
            if (!expected.Remove(Path.GetFileName(entry))) throw InstallFiles.UnsafePath();
        if (expected.Count != 0) throw InstallFiles.UnsafePath();

        var record = InstallFiles.OpenRegular(Path.Combine(root, "release-receipt.txt"));
        files.Add(record);
        var text = ReadAscii(record, 1024);
        record.Position = 0;
        if (Hash(record) != release.ReceiptHash) throw InstallFiles.UnsafePath();
        var lines = text.Split('\n');
        if (lines.Length != CheckedFiles.Length + 4 || lines[0] != "CF_DESKTOP_RELEASE_1" ||
            lines[1] != release.Version || !DesktopRelease.IsHex(lines[2], 64) || lines[lines.Length - 1] != "")
            throw InstallFiles.UnsafePath();
        for (var i = 0; i < CheckedFiles.Length; i++)
        {
            var source = InstallFiles.OpenRegular(Path.Combine(distribution, CheckedFiles[i]));
            files.Add(source);
            if (Hash(source) != lines[i + 3]) throw InstallFiles.UnsafePath();
        }
        return distribution;
    }

    private static void CheckDirectory(string directory)
    {
        for (var current = directory; current != null; current = Path.GetDirectoryName(current))
            if ((InstallFiles.Attributes(current) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != FileAttributes.Directory)
                throw InstallFiles.UnsafePath();
    }

    private static string Hash(Stream stream)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    private static string ReadAscii(Stream stream, int limit)
    {
        if (stream.Length > limit) throw InstallFiles.UnsafePath();
        using (var reader = new StreamReader(stream, Encoding.ASCII, false, 1024, true))
            return reader.ReadToEnd();
    }
}
