using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class Launcher
{
    internal const string ProductName = "Content Factory";

    [STAThread]
    private static int Main(string[] args)
    {
        var smoke = args.Length > 0 && args[0] == "--smoke-test";
        var updating = args.Length > 0 && args[0] == DesktopUpdates.ActivationArgument;
        var session = Guid.NewGuid();
        var port = 0;
        DesktopRelease activation = null;
        if (updating)
        {
            if (args.Length != 4 || !Guid.TryParseExact(args[1], "D", out session) ||
                !Int32.TryParse(args[2], NumberStyles.None, CultureInfo.InvariantCulture, out port) ||
                port == 8765 || port < 0 || port > 65535) return 2;
            activation = DesktopRelease.Parse(PayloadIdentity.BuildSha + " " + args[3]);
            if (activation == null) return 2;
        }
        else if (args.Length != 0 && (!smoke || (args.Length != 1 &&
            (args.Length != 3 || args[1] != "--smoke-session" || !Guid.TryParseExact(args[2], "D", out session)))))
            return 2;

        AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
        AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);

        try
        {
            var smokeFolder = smoke
                ? Path.GetFullPath(Path.Combine(Path.GetTempPath(), "ContentFactory-Smoke", session.ToString("D")))
                : null;
            var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!smoke && String.IsNullOrEmpty(local)) throw InstallFiles.UnsafePath();
            var profile = smoke ? Path.Combine(smokeFolder, "profile") : Path.GetFullPath(Path.Combine(local, "ContentFactory"));
            if (activation != null && !DesktopUpdates.IsCurrentDistribution(profile, activation)) return 2;
            using (var ready = activation == null ? null : DesktopUpdates.OpenActivation(session))
            using (var instance = new Mutex(false, MutexName(profile)))
            {
                var acquired = DesktopUpdates.Acquire(instance, updating ? 30000 : 0);
                try
                {
                    if (!acquired)
                    {
                        if (!smoke && !updating) MessageBox.Show("Content Factory уже запущена.", ProductName,
                            MessageBoxButtons.OK, MessageBoxIcon.Information);
                        return 3;
                    }

                    var report = smoke ? new SmokeReport(smokeFolder) : null;
                    if (report != null) report.Write();
                    var confirmed = false;
                    Action activate = null;
                    if (ready != null)
                    {
                        activate = () =>
                        {
                            DesktopUpdates.Activate(profile, activation);
                            ready.Set();
                            confirmed = true;
                        };
                    }

                    var recovering = false;
                    if (!smoke && !updating)
                    {
                        var active = DesktopUpdates.Active(profile);
                        if (active != null && !DesktopUpdates.IsCurrentDistribution(profile, active))
                        {
                            if (DesktopUpdates.TrySwitch(profile, active, 0, instance, ref acquired)) return 0;
                            recovering = true;
                        }
                    }

                    while (acquired)
                    {
                        DesktopRelease next;
                        using (var window = new LauncherWindow(profile, report, port, confirmed ? null : activate, recovering))
                        {
                            Application.Run(window);
                            if (report != null)
                            {
                                report.Write();
                                return report.Success ? 0 : 1;
                            }
                            if (updating && !confirmed) return 1;
                            next = window.PendingUpdate;
                            port = window.RestartPort;
                        }
                        if (next == null) return 0;
                        if (DesktopUpdates.TrySwitch(profile, next, port, instance, ref acquired)) return 0;
                        recovering = true;
                    }
                    return 3;
                }
                finally { if (acquired) instance.ReleaseMutex(); }
            }
        }
        catch (Exception error)
        {
            if (!smoke && !updating)
            {
                var failure = error as LaunchFailure;
                MessageBox.Show(failure == null ? "Не удалось открыть Content Factory. Распакуйте полный дистрибутив и повторите запуск." : failure.Message,
                    ProductName, MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            return 1;
        }
    }

    private static string MutexName(string profile)
    {
        using (var sha = SHA256.Create())
            return "Global\\ContentFactory-" + BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(profile.ToUpperInvariant()))).Replace("-", "");
    }
}

internal sealed class SmokeReport
{
    private readonly string directory;
    internal bool Success;
    internal string Stage = "starting";
    internal string Error = "incomplete";
    internal InstallResult Install;
    internal bool WebPanel;
    internal bool ProjectsApi;

    internal SmokeReport(string directory)
    {
        this.directory = directory;
    }

    internal void Write()
    {
        InstallFiles.EnsureDirectory(directory);
        var report = new JavaScriptSerializer().Serialize(new
        {
            success = Success, stage = Stage, error = Error, webPanel = WebPanel, projectsApi = ProjectsApi,
            installedFiles = Install == null ? 0 : Install.Installed,
            matchingFiles = Install == null ? 0 : Install.Matching,
        });
        var target = Path.Combine(directory, "report.json");
        var staged = Path.Combine(directory, ".report-" + Guid.NewGuid().ToString("N") + ".tmp");
        using (var file = new FileStream(InstallFiles.FileSystemPath(staged), FileMode.CreateNew, FileAccess.Write, FileShare.None))
        {
            try
            {
                var data = Encoding.UTF8.GetBytes(report);
                file.Write(data, 0, data.Length);
                file.Close();
                InstallFiles.Commit(staged, target);
            }
            finally
            {
                file.Close();
                InstallFiles.DiscardStagedFile(staged);
            }
        }
    }
}

internal sealed class LauncherWindow : Form
{
    private readonly string profile;
    private readonly string app;
    private readonly string distribution = AppDomain.CurrentDomain.BaseDirectory;
    private readonly SmokeReport smoke;
    private readonly int preferredPort;
    private readonly Action activate;
    private readonly bool recovering;
    private readonly TableLayoutPanel cover;
    private readonly Label heading;
    private readonly Label message;
    private readonly Button retry;
    private readonly ProgressBar progressBar;
    private WebView2 web;
    private CancellationTokenSource cancellation;
    private PanelProcess panel;
    private Uri origin;
    private Task startup;
    private bool closing;
    private bool allowClose;
    private Icon appIcon;
    private bool fullscreen;
    private FormWindowState windowedState;
    private FormBorderStyle windowedBorder;
    private Rectangle windowedBounds;
    private string stage;
    internal DesktopRelease PendingUpdate { get; private set; }
    internal int RestartPort { get; private set; }

    private static readonly Color Background = Color.FromArgb(18, 22, 31);
    private static readonly Color TextColor = Color.FromArgb(244, 246, 250);
    private static readonly Color Subtle = Color.FromArgb(181, 194, 214);
    private static readonly Color Accent = Color.FromArgb(187, 170, 255);

    internal LauncherWindow(string profile, SmokeReport smoke, int preferredPort, Action activate, bool recovering)
    {
        this.profile = profile;
        this.smoke = smoke;
        this.preferredPort = preferredPort;
        this.activate = activate;
        this.recovering = recovering;
        app = smoke == null ? DesktopUpdates.ApplicationDirectory(profile) : Path.Combine(profile, "app");
        Text = Launcher.ProductName;
        try { appIcon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
        catch (ArgumentException) { }
        catch (System.ComponentModel.Win32Exception) { }
        Icon = appIcon ?? SystemIcons.Application;
        BackColor = Background;
        ForeColor = TextColor;
        Font = new Font("Segoe UI", 10F);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(1160, 760);
        MinimumSize = new Size(490, 360);
        KeyPreview = true;
        StartPosition = FormStartPosition.CenterScreen;
        if (smoke != null)
        {
            var display = SystemInformation.VirtualScreen;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            Location = new Point(display.Right + 128, display.Bottom + 128);
        }

        var card = new TableLayoutPanel {AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Anchor = AnchorStyles.None,
            Margin = new Padding(24)};
        card.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 390));
        card.Controls.Add(new Label {Text = Launcher.ProductName, AutoSize = true, ForeColor = Accent,
            Font = new Font(Font, FontStyle.Bold), Margin = new Padding(1, 0, 0, 14)});
        heading = new Label {AutoSize = true, MaximumSize = new Size(390, 0),
            Font = new Font("Segoe UI", 22F, FontStyle.Bold), Margin = new Padding(0, 0, 0, 14)};
        card.Controls.Add(heading);
        message = new Label {AutoSize = true, MaximumSize = new Size(390, 0), ForeColor = Subtle,
            Margin = new Padding(1, 0, 0, 14), AccessibleName = "Состояние запуска"};
        card.Controls.Add(message);
        progressBar = new ProgressBar {Width = 387, Height = 6, Style = ProgressBarStyle.Marquee, MarqueeAnimationSpeed = 25,
            AccessibleName = "Ход установки", Margin = new Padding(1, 3, 0, 20)};
        card.Controls.Add(progressBar);
        var actions = new FlowLayoutPanel {AutoSize = true, WrapContents = false, Margin = Padding.Empty};
        retry = Button("Повторить", true);
        retry.Visible = false;
        retry.Click += (sender, args) => BeginStartup();
        actions.Controls.Add(retry);
        var help = Button("Справка", false);
        help.Click += (sender, args) => OpenHelp();
        actions.Controls.Add(help);
        card.Controls.Add(actions);

        cover = new TableLayoutPanel {Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 1, BackColor = Background};
        cover.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
        cover.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
        cover.Controls.Add(card, 0, 0);
        Controls.Add(cover);
        Shown += (sender, args) => BeginStartup();
        FormClosing += CloseRequested;
    }

    protected override bool ShowWithoutActivation { get { return smoke != null; } }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (disposing && appIcon != null)
        {
            appIcon.Dispose();
            appIcon = null;
        }
    }

    protected override bool ProcessCmdKey(ref Message keyMessage, Keys keyData)
    {
        if (keyData != Keys.F1) return base.ProcessCmdKey(ref keyMessage, keyData);
        OpenHelp();
        return true;
    }

    private Button Button(string text, bool primary)
    {
        var result = new Button {Text = text, AutoSize = true, FlatStyle = FlatStyle.Flat, Padding = new Padding(14, 4, 14, 4),
            Margin = new Padding(0, 0, 10, 0), BackColor = primary ? Accent : Background, ForeColor = primary ? Background : TextColor};
        result.FlatAppearance.BorderColor = primary ? Accent : Color.FromArgb(83, 103, 135);
        result.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(212, 200, 255) : Color.FromArgb(40, 43, 59);
        return result;
    }

    private void BeginStartup()
    {
        if (closing || (startup != null && !startup.IsCompleted)) return;
        if (cancellation != null) cancellation.Dispose();
        cancellation = new CancellationTokenSource();
        startup = Start(cancellation.Token);
    }

    private async Task Start(CancellationToken cancel)
    {
        cover.Show();
        cover.BringToFront();
        retry.Visible = false;
        progressBar.Show();
        progressBar.Style = ProgressBarStyle.Marquee;
        heading.Text = recovering ? "Запускаем предыдущую версию" : "Подготовка к запуску";
        SetStage("payload", "Проверяем архив приложения…");
        var progress = new Progress<int>(value =>
        {
            if (stage != "payload" || closing) return;
            progressBar.Style = ProgressBarStyle.Continuous;
            progressBar.Value = value;
            message.Text = "Проверяем и устанавливаем файлы · " + value + "%";
        });
        LaunchFailure failure;
        try
        {
            var result = await Task.Run(() => PayloadInstall.Run(Path.Combine(distribution, "payload.zip"), app, progress, cancel), cancel);
            if (smoke != null) smoke.Install = result;
            cancel.ThrowIfCancellationRequested();

            SetStage("webview_runtime", "Проверяем Microsoft WebView2…");
            var webData = Path.Combine(profile, "WebView2");
            InstallFiles.EnsureDirectory(webData);
            ConfigureWebViewEnvironment(webData);
            await Task.Run(() => EvergreenRuntime.EnsureAvailable(profile,
                () => UpdateProgressMessage("webview_runtime", "Загружаем и устанавливаем Microsoft WebView2…"), cancel), cancel);
            cancel.ThrowIfCancellationRequested();

            SetStage("runtime", "Запускаем локальную панель…");
            var current = new PanelProcess(app, profile, smoke != null, preferredPort,
                text => UpdateProgressMessage("runtime", text));
            panel = current;
            origin = await current.WaitForUrl(cancel);
            cancel.ThrowIfCancellationRequested();

            SetStage("webview", "Открываем студию…");
            await OpenWebView(webData, origin, cancel);
            if (smoke != null)
            {
                await VerifySmoke(origin, cancel);
                smoke.Stage = "complete";
                smoke.Error = null;
                smoke.Success = true;
                BeginInvoke(new Action(Close));
                return;
            }

            cover.Hide();
            web.BringToFront();
            web.Focus();
            if (activate != null) activate();
            ObserveExit(current);
            return;
        }
        catch (Exception error)
        {
            failure = error as LaunchFailure ?? FailureForStage();
        }
        await StopPanel();
        if (closing) return;
        if (smoke != null)
        {
            smoke.Error = failure.Code;
            BeginInvoke(new Action(Close));
        }
        else if (activate != null) BeginInvoke(new Action(Close));
        else DisplayFailure(failure);
    }

    private void SetStage(string code, string text)
    {
        stage = code;
        if (smoke != null) smoke.Stage = code;
        message.Text = text;
        progressBar.Style = ProgressBarStyle.Marquee;
    }

    private void UpdateProgressMessage(string phase, string text)
    {
        try
        {
            BeginInvoke(new Action(() =>
            {
                if (!closing && stage == phase) message.Text = text;
            }));
        }
        catch (InvalidOperationException) { }
    }

    private static void ConfigureWebViewEnvironment(string directory)
    {
        // WebView2 reads these overrides in this process before it creates a profile.
        foreach (var key in new[] { "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
            "WEBVIEW2_RELEASE_CHANNEL_PREFERENCE", "WEBVIEW2_CHANNEL_SEARCH_KIND", "WEBVIEW2_RELEASE_CHANNELS", "WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER" })
            Environment.SetEnvironmentVariable(key, null, EnvironmentVariableTarget.Process);
        Environment.SetEnvironmentVariable("WEBVIEW2_USER_DATA_FOLDER", directory, EnvironmentVariableTarget.Process);
    }

    private async Task OpenWebView(string directory, Uri address, CancellationToken cancel)
    {
        var options = new CoreWebView2EnvironmentOptions("--disable-background-networking --disable-sync");
        options.ReleaseChannels = CoreWebView2ReleaseChannels.Stable;
        var environment = await WithDeadline(CoreWebView2Environment.CreateAsync(null, directory, options), cancel, "webview_environment");
        if (!String.Equals(Path.GetFullPath(environment.UserDataFolder), directory, StringComparison.OrdinalIgnoreCase))
            throw new LaunchFailure("webview_profile", "Политика Microsoft WebView2 не позволяет открыть отдельный профиль Content Factory.");
        web = new WebView2 {Dock = DockStyle.Fill, DefaultBackgroundColor = Background};
        Controls.Add(web);
        cover.BringToFront();
        await WithDeadline(web.EnsureCoreWebView2Async(environment), cancel, "webview_initialize");
        var core = web.CoreWebView2;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.AreBrowserAcceleratorKeysEnabled = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.ContainsFullScreenElementChanged += (sender, args) => SetFullscreen(core.ContainsFullScreenElement);
        core.NavigationStarting += (sender, args) =>
        {
            if (SameOrigin(args.Uri, address)) return;
            args.Cancel = true;
            if (args.IsUserInitiated) OpenExternalLink(args.Uri);
        };
        core.FrameNavigationStarting += (sender, args) => args.Cancel = !SameOrigin(args.Uri, address);
        core.NewWindowRequested += (sender, args) =>
        {
            args.Handled = true;
            if (!args.IsUserInitiated) return;
            if (SameOrigin(args.Uri, address)) core.Navigate(args.Uri);
            else OpenExternalLink(args.Uri);
        };
        core.AddWebResourceRequestedFilter("http://*", CoreWebView2WebResourceContext.All);
        core.AddWebResourceRequestedFilter("https://*", CoreWebView2WebResourceContext.All);
        core.WebResourceRequested += (sender, args) =>
        {
            if (!SameOrigin(args.Request.Uri, address))
                args.Response = environment.CreateWebResourceResponse(null, 403, "Forbidden", "");
        };
        core.WebMessageReceived += (sender, args) =>
        {
            if (!SameOrigin(args.Source, address) || args.WebMessageAsJson != "\"content-factory-help\"") return;
            OpenHelp();
        };
        await WithDeadline(core.AddScriptToExecuteOnDocumentCreatedAsync(@"
            window.addEventListener('keydown', function (event) {
                if (event.key === 'F1') {
                    event.preventDefault();
                    if (!event.repeat) window.chrome.webview.postMessage('content-factory-help');
                } else if (event.key === 'Escape' && document.fullscreenElement) {
                    setTimeout(function () {
                        if (document.fullscreenElement) document.exitFullscreen().catch(function () {});
                    }, 0);
                }
            }, true);"), cancel, "webview_script");

        var loaded = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        EventHandler<CoreWebView2NavigationCompletedEventArgs> onLoad = (sender, args) => loaded.TrySetResult(args.IsSuccess);
        core.NavigationCompleted += onLoad;
        try
        {
            core.Navigate(address.AbsoluteUri);
            if (!await WithDeadline(loaded.Task, cancel, "webview_load")) throw FailureForStage();
        }
        finally { core.NavigationCompleted -= onLoad; }
    }

    private void SetFullscreen(bool active)
    {
        if (smoke != null || active == fullscreen) return;
        fullscreen = active;
        if (active)
        {
            var display = Screen.FromControl(this).Bounds;
            windowedState = WindowState;
            windowedBounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            windowedBorder = FormBorderStyle;
            WindowState = FormWindowState.Normal;
            FormBorderStyle = FormBorderStyle.None;
            Bounds = display;
        }
        else
        {
            FormBorderStyle = windowedBorder;
            Bounds = windowedBounds;
            WindowState = windowedState;
        }
    }

    private async Task VerifySmoke(Uri address, CancellationToken cancel)
    {
        SetStage("smoke_projects_api", "Проверяем список проектов…");
        var data = await ReadApi(address, "api/projects", cancel);
        object projects;
        if (data == null || !data.TryGetValue("projects", out projects) || !(projects is IList))
            throw new LaunchFailure("smoke_projects_api", "Панель не вернула список проектов.");
        smoke.ProjectsApi = true;
        SetStage("smoke_web_panel", "Проверяем панель в окне…");
        var deadline = Stopwatch.StartNew();
        while (deadline.Elapsed < TimeSpan.FromSeconds(15))
        {
            cancel.ThrowIfCancellationRequested();
            var visible = await WithDeadline(web.CoreWebView2.ExecuteScriptAsync(@"
                document.title.indexOf('Content Factory') === 0 && typeof loadProjects === 'function' &&
                !!document.getElementById('workspace') &&
                !!(document.querySelector('#projects .proj[data-project]') || document.getElementById('welcome'));"),
                cancel, "smoke_web_panel");
            if (visible == "true")
            {
                smoke.WebPanel = true;
                return;
            }
            await Task.Delay(200, cancel);
        }
        throw new LaunchFailure("smoke_web_panel", "Панель не появилась в окне Microsoft WebView2.");
    }

    private async void ObserveExit(PanelProcess current)
    {
        await current.Exited;
        if (closing || panel != current) return;
        var next = await current.UpdateAfterExit();
        if (closing || panel != current) return;
        var port = origin.Port;
        await StopPanel();
        if (closing) return;
        if (next == null || next.Version == PayloadIdentity.BuildSha)
        {
            DisplayFailure(new LaunchFailure("runtime_exit", "Локальная панель завершила работу. Повторите запуск."));
            return;
        }
        PendingUpdate = next;
        RestartPort = port;
        if (cancellation != null) cancellation.Dispose();
        allowClose = true;
        Close();
    }

    private async void CloseRequested(object sender, FormClosingEventArgs args)
    {
        if (allowClose) return;
        args.Cancel = true;
        if (closing) return;
        closing = true;
        if (web != null) web.Enabled = false;
        if (smoke == null && panel != null && origin != null && !panel.Exited.IsCompleted && !await IsIdle())
        {
            var result = MessageBox.Show(this, "Возможно, ещё выполняется задача. Закрытие окна остановит локальную панель и может прервать работу. Закрыть окно?",
                Launcher.ProductName, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2);
            if (result != DialogResult.Yes)
            {
                closing = false;
                if (web != null) web.Enabled = true;
                return;
            }
        }

        if (cancellation != null) cancellation.Cancel();
        if (startup != null) await startup;
        var stopped = await StopPanel();
        if (smoke != null && !stopped)
        {
            smoke.Success = false;
            smoke.Stage = "shutdown";
            smoke.Error = "shutdown_timeout";
        }
        if (cancellation != null) cancellation.Dispose();
        allowClose = true;
        BeginInvoke(new Action(Close));
    }

    private async Task<bool> IsIdle()
    {
        try
        {
            var data = await ReadApi(origin, "api/task", CancellationToken.None);
            object value;
            if (data == null || !data.TryGetValue("task", out value)) return false;
            if (value == null) return true;
            var task = value as Dictionary<string, object>;
            object status;
            return task != null && task.TryGetValue("status", out status) &&
                (Equals(status, "done") || Equals(status, "failed") || Equals(status, "cancelled"));
        }
        catch (Exception) { return false; }
    }

    private async Task<bool> StopPanel()
    {
        origin = null;
        SetFullscreen(false);
        if (web != null)
        {
            var view = web;
            web = null;
            view.Dispose();
        }
        var current = panel;
        panel = null;
        if (current == null) return true;
        using (current) return await current.Stop();
    }

    private static async Task<Dictionary<string, object>> ReadApi(Uri address, string route, CancellationToken cancel)
    {
        using (var http = new HttpClient(new HttpClientHandler {UseProxy = false, AllowAutoRedirect = false})
            {Timeout = TimeSpan.FromSeconds(3), MaxResponseContentBufferSize = 2 * 1024 * 1024})
        using (var response = await http.GetAsync(new Uri(address, route), cancel))
        {
            response.EnsureSuccessStatusCode();
            var body = await response.Content.ReadAsStringAsync();
            return new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(body);
        }
    }

    private static async Task WithDeadline(Task task, CancellationToken cancel, string code)
    {
        if (await Task.WhenAny(task, Task.Delay(TimeSpan.FromSeconds(40), cancel)) == task)
        {
            await task;
            return;
        }
        cancel.ThrowIfCancellationRequested();
        throw new LaunchFailure(code, "Microsoft WebView2 не ответил вовремя. Повторите запуск.");
    }

    private static async Task<T> WithDeadline<T>(Task<T> task, CancellationToken cancel, string code)
    {
        await WithDeadline((Task)task, cancel, code);
        return await task;
    }

    private static bool SameOrigin(string address, Uri origin)
    {
        Uri uri;
        return Uri.TryCreate(address, UriKind.Absolute, out uri) && uri.Scheme == origin.Scheme && uri.Host == origin.Host &&
            uri.Port == origin.Port && uri.UserInfo.Length == 0;
    }

    private void OpenExternalLink(string link)
    {
        Uri uri;
        if (smoke != null || !Uri.TryCreate(link, UriKind.Absolute, out uri) || uri.IsLoopback || uri.UserInfo.Length != 0 ||
            (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps)) return;
        OpenInShell(uri.AbsoluteUri, "Не удалось открыть ссылку в браузере.");
    }

    private void OpenHelp()
    {
        if (smoke != null) return;
        var document = Path.Combine(distribution, "START.html");
        if (File.Exists(document)) OpenInShell(document, "Не удалось открыть инструкцию START.html.");
        else MessageBox.Show(this, "Файл START.html должен находиться рядом с Content Factory.exe.", Launcher.ProductName,
            MessageBoxButtons.OK, MessageBoxIcon.Information);
    }

    private void OpenInShell(string target, string error)
    {
        try { using (Process.Start(new ProcessStartInfo(target) {UseShellExecute = true})) { } }
        catch (System.ComponentModel.Win32Exception)
        {
            MessageBox.Show(this, error, Launcher.ProductName, MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
    }

    private void DisplayFailure(LaunchFailure failure)
    {
        cover.Show();
        cover.BringToFront();
        progressBar.Hide();
        heading.Text = "Запуск не завершён";
        message.Text = failure.Message;
        retry.Show();
        retry.Focus();
    }

    private LaunchFailure FailureForStage()
    {
        switch (stage)
        {
            case "payload": return new LaunchFailure(stage, "Не удалось установить файлы. Проверьте доступ и свободное место на системном диске, затем повторите запуск.");
            case "webview_runtime": return new LaunchFailure(stage, "Не удалось подготовить Microsoft WebView2. Проверьте подключение к интернету и повторите запуск.");
            case "runtime": return new LaunchFailure(stage, "Не удалось запустить локальную панель. Повторите запуск или откройте справку.");
            default: return new LaunchFailure(stage, "Не удалось открыть окно Content Factory. Повторите запуск.");
        }
    }
}
