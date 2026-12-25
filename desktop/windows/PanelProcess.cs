using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

internal sealed class PanelProcess : IDisposable
{
    private readonly Process process;
    private readonly SafeFileHandle job;
    private readonly TaskCompletionSource<Uri> ready = new TaskCompletionSource<Uri>(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly TaskCompletionSource<bool> exited = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly Task output;
    private DesktopRelease requestedUpdate;
    private bool sawUpdate;

    internal PanelProcess(string app, string profile, bool smoke, int preferredPort, Action<string> status)
    {
        var python = Path.Combine(app, "runtime", "python", "python.exe");
        var script = Path.Combine(app, "scripts", "desktop_runtime.py");
        var arguments = "-I -B -X utf8 -u \"" + script + "\"";
        if (preferredPort != 0) arguments += " --desktop-port " + preferredPort.ToString(CultureInfo.InvariantCulture);
        var start = new ProcessStartInfo(python, arguments)
        {
            WorkingDirectory = app,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        if (smoke) IsolateEnvironment(start, app, profile);
        else
        {
            start.EnvironmentVariables["CF_DESKTOP_UPDATE_PROFILE"] = profile;
            start.EnvironmentVariables["CF_DESKTOP_BUILD_SHA"] = PayloadIdentity.BuildSha;
        }

        job = CreateJobObject(IntPtr.Zero, null);
        process = new Process {StartInfo = start, EnableRaisingEvents = true};
        process.Exited += (sender, args) => exited.TrySetResult(true);
        try
        {
            var limits = new JobLimits();
            limits.Basic.Flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (job.IsInvalid || !SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(typeof(JobLimits))))
                throw new LaunchFailure("runtime_job", "Не удалось подготовить запуск локальной панели.");
            if (!process.Start()) throw StartFailure();
            if (!AssignProcessToJobObject(job, process.Handle))
            {
                TryKill();
                throw new LaunchFailure("runtime_job", "Не удалось безопасно запустить локальную панель.");
            }
            process.ErrorDataReceived += (sender, args) => { };
            process.BeginErrorReadLine();
            output = ReadOutput(status);
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    internal Task Exited { get { return exited.Task; } }

    internal async Task<Uri> WaitForUrl(CancellationToken cancel)
    {
        var timeout = Task.Delay(TimeSpan.FromMinutes(20), cancel);
        if (await Task.WhenAny(ready.Task, timeout) == ready.Task) return await ready.Task;
        cancel.ThrowIfCancellationRequested();
        throw new LaunchFailure("runtime_timeout", "Локальная панель не ответила вовремя. Повторите запуск.");
    }

    private async Task ReadOutput(Action<string> status)
    {
        try
        {
            string line;
            while ((line = await process.StandardOutput.ReadLineAsync().ConfigureAwait(false)) != null)
            {
                if (line.StartsWith("CF_READY ", StringComparison.Ordinal))
                {
                    Uri address;
                    var text = line.Substring(9);
                    if (Uri.TryCreate(text, UriKind.Absolute, out address) && address.Scheme == Uri.UriSchemeHttp &&
                        address.Host == IPAddress.Loopback.ToString() && address.Port > 0 && address.Port != 8765 &&
                        text == "http://127.0.0.1:" + address.Port + "/")
                        ready.TrySetResult(address);
                    else ready.TrySetException(StartFailure());
                }
                else if (!ready.Task.IsCompleted && line.StartsWith("CF_STATUS ", StringComparison.Ordinal))
                {
                    var message = ProtocolText(line.Substring(10));
                    if (message != null) status(message);
                }
                else if (!ready.Task.IsCompleted && line.StartsWith("CF_ERROR ", StringComparison.Ordinal))
                {
                    var message = ProtocolText(line.Substring(9));
                    ready.TrySetException(message == null ? StartFailure() : new LaunchFailure("runtime_error", message));
                }
                else if (ready.Task.Status == TaskStatus.RanToCompletion && line.StartsWith("CF_UPDATE ", StringComparison.Ordinal))
                {
                    requestedUpdate = sawUpdate ? null : DesktopRelease.Parse(line.Substring(10));
                    sawUpdate = true;
                }
            }
        }
        catch (IOException) { }
        catch (ObjectDisposedException) { }
        finally { ready.TrySetException(StartFailure()); }
    }

    internal async Task<DesktopRelease> UpdateAfterExit()
    {
        await exited.Task;
        if (await Task.WhenAny(output, Task.Delay(3000)) != output) return null;
        try { return process.ExitCode == 0 ? requestedUpdate : null; }
        catch (InvalidOperationException) { return null; }
    }

    private static string ProtocolText(string message)
    {
        if (message.Length == 0 || message.Length > 240) return null;
        foreach (var ch in message)
            if (Char.IsControl(ch)) return null;
        return message;
    }

    internal async Task<bool> Stop()
    {
        // stdin carries exactly one short command; stdout and stderr keep draining.
        if (!exited.Task.IsCompleted)
        {
            try
            {
                process.StandardInput.WriteLine("CF_STOP");
                process.StandardInput.Close();
            }
            catch (IOException) { }
            catch (InvalidOperationException) { }
        }
        var graceful = await Task.WhenAny(exited.Task, Task.Delay(TimeSpan.FromSeconds(10))) == exited.Task;
        if (!graceful)
        {
            job.Dispose();
            await Task.WhenAny(exited.Task, Task.Delay(TimeSpan.FromSeconds(2)));
        }
        await Task.WhenAny(output, Task.Delay(TimeSpan.FromSeconds(1)));
        return graceful;
    }

    public void Dispose()
    {
        job.Dispose();
        process.Dispose();
    }

    private void TryKill()
    {
        try { if (!process.HasExited) process.Kill(); }
        catch (InvalidOperationException) { }
        catch (System.ComponentModel.Win32Exception) { }
    }

    private static LaunchFailure StartFailure()
    {
        return new LaunchFailure("runtime_start", "Локальная панель завершилась до запуска. Повторите запуск или откройте справку.");
    }

    private static void IsolateEnvironment(ProcessStartInfo start, string app, string root)
    {
        var temp = Path.Combine(root, "Temp");
        var local = Path.Combine(root, "Local");
        var roaming = Path.Combine(root, "Roaming");
        InstallFiles.EnsureDirectory(temp);
        InstallFiles.EnsureDirectory(local);
        InstallFiles.EnsureDirectory(roaming);
        var env = start.EnvironmentVariables;
        env.Clear();
        foreach (var key in new[] { "SystemRoot", "windir", "COMSPEC", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432" })
        {
            var value = Environment.GetEnvironmentVariable(key);
            if (!String.IsNullOrEmpty(value)) env[key] = value;
        }
        env["LOCALAPPDATA"] = local;
        env["APPDATA"] = roaming;
        env["USERPROFILE"] = root;
        env["TEMP"] = temp;
        env["TMP"] = temp;
        env["TMPDIR"] = temp;
        env["PATH"] = String.Join(";", Path.Combine(app, "runtime", "python"), Path.Combine(app, "runtime", "node"), Environment.SystemDirectory);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct BasicJobLimits
    {
        internal long ProcessTime;
        internal long JobTime;
        internal uint Flags;
        internal UIntPtr MinimumWorkingSet;
        internal UIntPtr MaximumWorkingSet;
        internal uint ActiveProcesses;
        internal UIntPtr Affinity;
        internal uint Priority;
        internal uint Scheduling;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JobLimits
    {
        internal BasicJobLimits Basic;
        internal ulong ReadOperations;
        internal ulong WriteOperations;
        internal ulong OtherOperations;
        internal ulong ReadBytes;
        internal ulong WrittenBytes;
        internal ulong OtherBytes;
        internal UIntPtr ProcessMemory;
        internal UIntPtr JobMemory;
        internal UIntPtr PeakProcessMemory;
        internal UIntPtr PeakJobMemory;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateJobObject(IntPtr attributes, string name);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(SafeFileHandle job, uint infoClass, ref JobLimits limits, uint size);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(SafeFileHandle job, IntPtr process);
}
