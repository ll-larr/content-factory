using System;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;

internal static class EvergreenRuntime
{
    private const string SetupUrl = "https://go.microsoft.com/fwlink/p/?LinkId=2124703";

    internal static async Task EnsureAvailable(string profile, Action installing, CancellationToken cancel)
    {
        if (IsAvailable()) return;
        using (var identity = WindowsIdentity.GetCurrent())
        {
            if (new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
                throw new LaunchFailure("webview_elevated", "Чтобы установить Microsoft WebView2 для этого пользователя, откройте Content Factory обычным двойным щелчком.");
        }

        installing();
        var folder = Path.Combine(profile, "Setup");
        InstallFiles.EnsureDirectory(folder);
        var setup = Path.Combine(folder, "WebView2-" + Guid.NewGuid().ToString("N") + ".exe");
        byte[] installer;
        using (var http = new HttpClient {Timeout = TimeSpan.FromMinutes(2), MaxResponseContentBufferSize = 12 * 1024 * 1024})
        using (var response = await http.GetAsync(SetupUrl, cancel).ConfigureAwait(false))
        {
            response.EnsureSuccessStatusCode();
            var origin = response.RequestMessage.RequestUri;
            if (origin.Scheme != Uri.UriSchemeHttps || !origin.Host.EndsWith(".microsoft.com", StringComparison.OrdinalIgnoreCase))
                throw InvalidSignature();
            installer = await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
        }

        using (var file = new FileStream(InstallFiles.FileSystemPath(setup), FileMode.CreateNew, FileAccess.Write, FileShare.None))
        {
            try
            {
                await file.WriteAsync(installer, 0, installer.Length, cancel).ConfigureAwait(false);
                file.Close();
                await RunInstaller(setup, folder, cancel).ConfigureAwait(false);
            }
            finally
            {
                file.Close();
                InstallFiles.DiscardStagedFile(setup);
            }
        }
        for (var attempt = 0; attempt < 10; attempt++)
        {
            if (IsAvailable()) return;
            await Task.Delay(500, cancel).ConfigureAwait(false);
        }
        throw SetupFailed();
    }

    private static bool IsAvailable()
    {
        try
        {
            Version version;
            var value = CoreWebView2Environment.GetAvailableBrowserVersionString();
            return Version.TryParse(value, out version) && version.Major > 0;
        }
        catch (WebView2RuntimeNotFoundException) { return false; }
    }

    private static async Task RunInstaller(string setup, string folder, CancellationToken cancel)
    {
        using (var locked = InstallFiles.OpenRegular(setup))
        {
            if (!MicrosoftSigned(setup, locked.SafeFileHandle.DangerousGetHandle())) throw InvalidSignature();
            cancel.ThrowIfCancellationRequested();
            var start = new ProcessStartInfo(setup, "/silent /install")
            {
                WorkingDirectory = folder, UseShellExecute = false, CreateNoWindow = true,
            };
            using (var process = Process.Start(start))
            {
                if (process == null) throw SetupFailed();
                var exited = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                process.Exited += (sender, args) => exited.TrySetResult(true);
                process.EnableRaisingEvents = true;
                var deadline = Task.Delay(TimeSpan.FromMinutes(8), cancel);
                if (await Task.WhenAny(exited.Task, deadline).ConfigureAwait(false) != exited.Task)
                {
                    try { if (!process.HasExited) process.Kill(); }
                    catch (InvalidOperationException) { }
                    catch (System.ComponentModel.Win32Exception) { }
                    cancel.ThrowIfCancellationRequested();
                    throw SetupFailed();
                }
                if (process.ExitCode != 0 && !IsAvailable()) throw SetupFailed();
            }
        }
    }

    private static LaunchFailure InvalidSignature()
    {
        return new LaunchFailure("webview_signature", "Не удалось подтвердить подпись установщика Microsoft WebView2. Повторите загрузку из приложения.");
    }

    private static LaunchFailure SetupFailed()
    {
        return new LaunchFailure("webview_install", "Microsoft WebView2 не удалось установить. Проверьте подключение к интернету и повторите запуск.");
    }

    private static bool MicrosoftSigned(string path, IntPtr fileHandle)
    {
        var info = new TrustFile {Size = (uint)Marshal.SizeOf(typeof(TrustFile)), Path = path, FileHandle = fileHandle};
        var action = new Guid("00AAC56B-CD44-11d0-8CC2-00C04FC295EE"); // WINTRUST_ACTION_GENERIC_VERIFY_V2
        var data = new TrustData
        {
            Size = (uint)Marshal.SizeOf(typeof(TrustData)),
            UiChoice = 2, UnionChoice = 1, StateAction = 1, ProviderFlags = 0x80,
            FileInfo = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(TrustFile))),
        };
        Marshal.StructureToPtr(info, data.FileInfo, false);
        try
        {
            if (WinVerifyTrust(new IntPtr(-1), ref action, ref data) != 0) return false;
            var provider = WTHelperProvDataFromStateData(data.StateData);
            if (provider == IntPtr.Zero) return false;
            var signer = WTHelperGetProvSignerFromChain(provider, 0, false, 0);
            if (signer == IntPtr.Zero) return false;
            var certificate = WTHelperGetProvCertFromChain(signer, 0);
            if (certificate == IntPtr.Zero) return false;
            var details = (ProviderCertificate)Marshal.PtrToStructure(certificate, typeof(ProviderCertificate));
            if (details.Certificate == IntPtr.Zero) return false;
            using (var publisher = new X509Certificate2(details.Certificate))
                return String.Equals(publisher.GetNameInfo(X509NameType.SimpleName, false), "Microsoft Corporation", StringComparison.OrdinalIgnoreCase);
        }
        finally
        {
            data.StateAction = 2;
            WinVerifyTrust(new IntPtr(-1), ref action, ref data);
            Marshal.DestroyStructure(data.FileInfo, typeof(TrustFile));
            Marshal.FreeHGlobal(data.FileInfo);
        }
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct TrustFile
    {
        internal uint Size;
        [MarshalAs(UnmanagedType.LPWStr)] internal string Path;
        internal IntPtr FileHandle;
        internal IntPtr KnownSubject;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct TrustData
    {
        internal uint Size;
        internal IntPtr PolicyCallbackData;
        internal IntPtr ClientData;
        internal uint UiChoice;
        internal uint RevocationChecks;
        internal uint UnionChoice;
        internal IntPtr FileInfo;
        internal uint StateAction;
        internal IntPtr StateData;
        internal IntPtr UrlReference;
        internal uint ProviderFlags;
        internal uint UiContext;
        internal IntPtr SignatureSettings;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProviderCertificate
    {
        internal uint Size;
        internal IntPtr Certificate;
    }

    [DllImport("wintrust.dll", ExactSpelling = true)]
    private static extern int WinVerifyTrust(IntPtr window, ref Guid action, ref TrustData data);

    [DllImport("wintrust.dll", ExactSpelling = true)]
    private static extern IntPtr WTHelperProvDataFromStateData(IntPtr stateData);

    [DllImport("wintrust.dll", ExactSpelling = true)]
    private static extern IntPtr WTHelperGetProvSignerFromChain(IntPtr data, uint signer, bool counterSigner, uint counterIndex);

    [DllImport("wintrust.dll", ExactSpelling = true)]
    private static extern IntPtr WTHelperGetProvCertFromChain(IntPtr signer, uint certificate);
}
