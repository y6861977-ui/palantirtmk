using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Palantirmk.Client;

/// <summary>Operator window: shows the server web interface inside a native window.</summary>
public sealed class MainForm : Form
{
    private static readonly Color PageBackground = Color.FromArgb(244, 246, 248);
    private static readonly Color TextColor = Color.FromArgb(29, 39, 51);
    private static readonly Color MutedColor = Color.FromArgb(106, 118, 134);
    private static readonly Color ErrorColor = Color.FromArgb(197, 59, 59);
    private static readonly Color AccentColor = Color.FromArgb(46, 125, 91);

    private static readonly TimeSpan DownloadStartDelay = TimeSpan.FromSeconds(2);

    private readonly WebView2 _webView = new();
    private readonly Panel _errorPanel = new();
    private readonly Label _errorTitle = new();
    private readonly Label _errorDetail = new();
    private readonly NotifyIcon _tray = new();
    private readonly ToolStripMenuItem _autoStartItem = new("Запускать при входе в Windows");

    private ClientConfig _config;
    private bool _exiting;
    private bool _fullScreen;
    private Rectangle _normalBounds;
    private bool _certificateRejected;
    private bool _pageShown;
    private ulong _navigationId;
    private ulong? _blockedNavigationId;
    private ulong? _downloadNavigationId;
    private bool _trayHintShown;
    private bool _webViewAvailable;

    public MainForm()
    {
        _config = ClientConfig.Load();

        Text = RunningInstance.WindowTitle;
        Width = 1366;
        Height = 820;
        MinimumSize = new Size(800, 600);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = PageBackground;
        try
        {
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;
        }
        catch (ArgumentException)
        {
        }

        BuildLayout();
        BuildTray();

        Shown += async (_, _) => await StartAsync();
        FormClosing += OnFormClosing;
        FormClosed += (_, _) =>
        {
            _tray.Visible = false;
            _tray.Dispose();
        };
    }

    private void BuildLayout()
    {
        _errorPanel.Dock = DockStyle.Fill;
        _errorPanel.BackColor = PageBackground;
        _errorPanel.Visible = false;

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 5,
            Padding = new Padding(40, 24, 40, 24),
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 42));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 58));

        _errorTitle.AutoSize = true;
        _errorTitle.Anchor = AnchorStyles.None;
        _errorTitle.Font = new Font("Segoe UI", 16f, FontStyle.Bold);
        _errorTitle.ForeColor = TextColor;
        _errorTitle.Text = "Нет связи с сервером";
        _errorTitle.Margin = new Padding(0, 0, 0, 10);

        _errorDetail.AutoSize = true;
        _errorDetail.Anchor = AnchorStyles.None;
        _errorDetail.MaximumSize = new Size(640, 0);
        _errorDetail.TextAlign = ContentAlignment.MiddleCenter;
        _errorDetail.Font = new Font("Segoe UI", 10.5f);
        _errorDetail.ForeColor = MutedColor;
        _errorDetail.Margin = new Padding(0, 0, 0, 18);

        var buttons = new FlowLayoutPanel
        {
            AutoSize = true,
            Anchor = AnchorStyles.None,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            Margin = new Padding(0),
        };
        var retryButton = new Button
        {
            Text = "Повторить",
            AutoSize = true,
            Padding = new Padding(14, 5, 14, 5),
            BackColor = AccentColor,
            ForeColor = Color.White,
            FlatStyle = FlatStyle.Flat,
        };
        retryButton.Click += (_, _) => NavigateToServer();
        var changeButton = new Button
        {
            Text = "Изменить адрес сервера",
            AutoSize = true,
            Padding = new Padding(14, 5, 14, 5),
            Margin = new Padding(10, 3, 3, 3),
        };
        changeButton.Click += (_, _) =>
        {
            if (ShowSetupDialog())
            {
                NavigateToServer();
            }
        };
        buttons.Controls.Add(retryButton);
        buttons.Controls.Add(changeButton);

        layout.Controls.Add(_errorTitle, 0, 1);
        layout.Controls.Add(_errorDetail, 0, 2);
        layout.Controls.Add(buttons, 0, 3);
        _errorPanel.Controls.Add(layout);

        _webView.Dock = DockStyle.Fill;
        _webView.DefaultBackgroundColor = PageBackground;
        Controls.Add(_webView);
        Controls.Add(_errorPanel);
        _errorPanel.BringToFront();
    }

    private void BuildTray()
    {
        var menu = new ContextMenuStrip();
        menu.Items.Add("Открыть Palantirmk", null, (_, _) => RestoreWindow());
        menu.Items.Add("Адрес сервера…", null, (_, _) =>
        {
            if (ShowSetupDialog())
            {
                RestoreWindow();
                NavigateToServer();
            }
        });
        _autoStartItem.CheckOnClick = true;
        _autoStartItem.Checked = _config.AutoStart;
        _autoStartItem.Click += (_, _) => ApplyAutoStart(_autoStartItem.Checked);
        menu.Items.Add(_autoStartItem);
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Выход", null, (_, _) => ExitProgram());

        _tray.Icon = Icon ?? SystemIcons.Application;
        _tray.Text = "Palantirmk — Видеонаблюдение";
        _tray.ContextMenuStrip = menu;
        _tray.Visible = true;
        _tray.DoubleClick += (_, _) => RestoreWindow();
    }

    private async Task StartAsync()
    {
        try
        {
            // Keep cookies and the session out of the program folder: an
            // all-users install in Program Files is read-only for operators.
            var userDataFolder = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Palantirmk",
                "WebView2");
            Directory.CreateDirectory(userDataFolder);
            var environment = await CoreWebView2Environment.CreateAsync(null, userDataFolder);
            await _webView.EnsureCoreWebView2Async(environment);
        }
        catch (Exception ex) when (ex is WebView2RuntimeNotFoundException or InvalidOperationException or IOException or UnauthorizedAccessException)
        {
            ShowError(
                "Не удалось открыть окно просмотра",
                "На компьютере не установлен компонент Microsoft Edge WebView2 Runtime. "
                + "Установите его из установочного комплекта Palantirmk и запустите программу снова."
                + Environment.NewLine + ex.Message);
            return;
        }

        _webViewAvailable = true;
        var core = _webView.CoreWebView2;
        core.Settings.AreDevToolsEnabled = Environment.GetCommandLineArgs()
            .Contains("--devtools", StringComparer.OrdinalIgnoreCase);
        core.Settings.AreDefaultContextMenusEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.IsSwipeNavigationEnabled = false;
        core.Settings.IsZoomControlEnabled = true;

        core.ServerCertificateErrorDetected += OnServerCertificateError;
        core.NavigationStarting += OnNavigationStarting;
        core.FrameNavigationStarting += OnFrameNavigationStarting;
        core.LaunchingExternalUriScheme += OnLaunchingExternalUriScheme;
        core.NewWindowRequested += OnNewWindowRequested;
        core.DownloadStarting += OnDownloadStarting;
        core.PermissionRequested += OnPermissionRequested;
        core.NavigationCompleted += OnNavigationCompleted;
        core.ContainsFullScreenElementChanged += OnContainsFullScreenElementChanged;
        core.WebMessageReceived += OnWebMessageReceived;
        await core.AddScriptToExecuteOnDocumentCreatedAsync(KeyboardScript);

        if (!_config.HasServer)
        {
            if (!ShowSetupDialog())
            {
                ExitProgram();
                return;
            }
        }

        NavigateToServer();
    }

    private bool ShowSetupDialog()
    {
        using var form = new SetupForm(_config);
        if (!Visible)
        {
            // Opened from the tray: there is no visible owner to center on.
            form.StartPosition = FormStartPosition.CenterScreen;
        }

        var result = Visible ? form.ShowDialog(this) : form.ShowDialog();
        if (result != DialogResult.OK)
        {
            return false;
        }

        _config = form.Result;
        try
        {
            _config.Save();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            MessageBox.Show(
                this,
                "Не удалось сохранить настройки: " + ex.Message,
                "Palantirmk",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning);
            return false;
        }

        _autoStartItem.Checked = _config.AutoStart;
        return true;
    }

    private void NavigateToServer()
    {
        if (!_webViewAvailable || _webView.CoreWebView2 is null || !_config.HasServer)
        {
            return;
        }

        _pageShown = false;
        HideError();
        _webView.CoreWebView2.Navigate(_config.ServerUrl);
    }

    private void ShowError(string title, string detail)
    {
        _errorTitle.Text = title;
        _errorDetail.Text = detail;
        _errorPanel.Visible = true;
        _errorPanel.BringToFront();
        _webView.Visible = false;
    }

    private void HideError()
    {
        _errorPanel.Visible = false;
        _webView.Visible = true;
    }

    private void OnServerCertificateError(object? sender, CoreWebView2ServerCertificateErrorDetectedEventArgs e)
    {
        string? fingerprint = null;
        try
        {
            using var certificate = e.ServerCertificate.ToX509Certificate2();
            fingerprint = ServerProbe.ComputeFingerprint(certificate);
        }
        catch (Exception ex) when (ex is ArgumentException or InvalidOperationException)
        {
        }

        if (fingerprint is not null
            && string.Equals(fingerprint, _config.CertificateSha256, StringComparison.OrdinalIgnoreCase))
        {
            e.Action = CoreWebView2ServerCertificateErrorAction.AlwaysAllow;
            return;
        }

        // A picture or a frame from another site must not look like a changed
        // server certificate.
        _certificateRejected |= NavigationPolicy.IsServerAddress(e.RequestUri, _config.ServerUrl);
        e.Action = CoreWebView2ServerCertificateErrorAction.Cancel;
    }

    /// <summary>
    /// Keeps the window on the configured server. Redirects raise this event too,
    /// with the same navigation id.
    /// </summary>
    private void OnNavigationStarting(object? sender, CoreWebView2NavigationStartingEventArgs e)
    {
        _navigationId = e.NavigationId;
        _certificateRejected = false;

        var action = NavigationPolicy.Classify(e.Uri, _config.ServerUrl);
        if (action == LinkAction.OpenInside)
        {
            return;
        }

        e.Cancel = true;
        _blockedNavigationId = e.NavigationId;
        if (action == LinkAction.OpenInBrowser)
        {
            ExternalBrowser.Open(e.Uri);
        }
    }

    private void OnFrameNavigationStarting(object? sender, CoreWebView2NavigationStartingEventArgs e)
    {
        e.Cancel = !NavigationPolicy.IsFrameAllowed(e.Uri, _config.ServerUrl);
    }

    private static void OnLaunchingExternalUriScheme(
        object? sender, CoreWebView2LaunchingExternalUriSchemeEventArgs e)
    {
        // Without this WebView2 offers to start the program behind the link.
        e.Cancel = true;
    }

    private async void OnNavigationCompleted(object? sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        var facts = new NavigationFacts(
            e.IsSuccess,
            e.HttpStatusCode,
            IsLatest: e.NavigationId == _navigationId,
            Canceled: e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled,
            Aborted: e.WebErrorStatus == CoreWebView2WebErrorStatus.ConnectionAborted,
            BecameDownload: e.NavigationId == _downloadNavigationId,
            BlockedByClient: e.NavigationId == _blockedNavigationId,
            CertificateRejected: _certificateRejected,
            PageAlreadyShown: _pageShown);
        var outcome = NavigationPolicy.Explain(facts);
        if (outcome == NavigationOutcome.MaybeDownload)
        {
            await Task.Delay(DownloadStartDelay);
            if (IsDisposed)
            {
                return;
            }

            outcome = NavigationPolicy.Explain(facts with
            {
                IsLatest = e.NavigationId == _navigationId,
                BecameDownload = e.NavigationId == _downloadNavigationId,
                WaitedForDownload = true,
            });
        }

        switch (outcome)
        {
            case NavigationOutcome.Loaded:
                _pageShown = true;
                HideError();
                return;

            case NavigationOutcome.Ignored:
                return;

            case NavigationOutcome.CertificateChanged:
                ShowError(
                    "Сертификат сервера изменился",
                    $"Клиент доверяет только сохранённому сертификату сервера {_config.ServerUrl}. "
                    + "Если мини-ПК переустановили или сменили сертификат, откройте «Изменить адрес сервера» "
                    + "и подтвердите новый сертификат.");
                break;

            case NavigationOutcome.ServerError:
                ShowError(
                    "Сервер ответил ошибкой",
                    $"Сервер {_config.ServerUrl} на связи, но не открыл страницу (код {e.HttpStatusCode}). "
                    + "Если мини-ПК только что включили, подождите минуту и нажмите «Повторить».");
                break;

            case NavigationOutcome.LeftServer:
                ShowError(
                    "Сервер направил на другой адрес",
                    $"Вместо страницы {_config.ServerUrl} сервер предложил другой адрес. "
                    + "Внутри этого окна открывается только сам сервер. Проверьте адрес сервера.");
                break;

            default:
                ShowError(
                    "Нет связи с сервером",
                    $"Не удалось открыть {_config.ServerUrl}. Проверьте, что мини-ПК включён, "
                    + "сеть в порядке, и нажмите «Повторить».");
                break;
        }

        _pageShown = false;
    }

    private void OnNewWindowRequested(object? sender, CoreWebView2NewWindowRequestedEventArgs e)
    {
        e.Handled = true;
        switch (NavigationPolicy.Classify(e.Uri, _config.ServerUrl))
        {
            case LinkAction.OpenInside:
                _webView.CoreWebView2.Navigate(e.Uri);
                break;

            case LinkAction.OpenInBrowser:
                ExternalBrowser.Open(e.Uri);
                break;
        }
    }

    private void OnDownloadStarting(object? sender, CoreWebView2DownloadStartingEventArgs e)
    {
        _downloadNavigationId = _navigationId;
        var suggested = Path.GetFileName(e.ResultFilePath);
        if (string.IsNullOrWhiteSpace(suggested))
        {
            suggested = "palantirmk-video.mp4";
        }

        using var dialog = new SaveFileDialog
        {
            Title = "Сохранить файл",
            FileName = suggested,
            Filter = "Все файлы (*.*)|*.*",
            OverwritePrompt = true,
        };
        var downloads = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
        if (Directory.Exists(downloads))
        {
            dialog.InitialDirectory = downloads;
        }

        if (dialog.ShowDialog(this) == DialogResult.OK)
        {
            e.ResultFilePath = dialog.FileName;
            e.Handled = true;
        }
        else
        {
            e.Cancel = true;
        }
    }

    private void OnPermissionRequested(object? sender, CoreWebView2PermissionRequestedEventArgs e)
    {
        e.State = CoreWebView2PermissionState.Deny;
    }

    private void OnContainsFullScreenElementChanged(object? sender, object e)
    {
        if (_webView.CoreWebView2 is null)
        {
            return;
        }

        ToggleFullScreen(_webView.CoreWebView2.ContainsFullScreenElement);
    }

    // The page runs inside WebView2 and takes keyboard focus, so F11 and Esc are
    // caught by a tiny script that posts a message back to the host window.
    private const string KeyboardScript = """
        document.addEventListener('keydown', function (e) {
          if (e.key === 'F11') {
            e.preventDefault();
            window.chrome.webview.postMessage('toggle-fullscreen');
          } else if (e.key === 'Escape') {
            window.chrome.webview.postMessage('escape');
          }
        }, true);
        """;

    private void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        string? message;
        try
        {
            message = e.TryGetWebMessageAsString();
        }
        catch (ArgumentException)
        {
            return;
        }

        if (message == "toggle-fullscreen")
        {
            ToggleFullScreen(!_fullScreen);
        }
        else if (message == "escape" && _fullScreen)
        {
            ToggleFullScreen(false);
        }
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.F11)
        {
            ToggleFullScreen(!_fullScreen);
            return true;
        }

        if (keyData == Keys.Escape && _fullScreen)
        {
            ToggleFullScreen(false);
            return true;
        }

        return base.ProcessCmdKey(ref msg, keyData);
    }

    private void ToggleFullScreen(bool enable)
    {
        if (enable == _fullScreen)
        {
            return;
        }

        if (enable)
        {
            _normalBounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            FormBorderStyle = FormBorderStyle.None;
            WindowState = FormWindowState.Normal;
            WindowState = FormWindowState.Maximized;
            _fullScreen = true;
        }
        else
        {
            FormBorderStyle = FormBorderStyle.Sizable;
            WindowState = FormWindowState.Normal;
            Bounds = _normalBounds;
            _fullScreen = false;
        }
    }

    private void ApplyAutoStart(bool enabled)
    {
        try
        {
            AutoStart.Set(enabled);
            _config.AutoStart = enabled;
            _config.Save();
        }
        catch (Exception ex) when (ex is UnauthorizedAccessException or IOException or System.Security.SecurityException)
        {
            _autoStartItem.Checked = _config.AutoStart;
            MessageBox.Show(
                this,
                "Не удалось изменить автозапуск: " + ex.Message,
                "Palantirmk",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning);
        }
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == RunningInstance.ShowMessage)
        {
            RestoreWindow();
            return;
        }

        base.WndProc(ref m);
    }

    private void RestoreWindow()
    {
        // While a dialog is open it is the only window that takes input.
        var dialog = Application.OpenForms.Cast<Form>().LastOrDefault(form => form.Modal);
        if (dialog is not null && !Visible)
        {
            dialog.Activate();
            return;
        }

        Show();
        if (WindowState == FormWindowState.Minimized)
        {
            RunningInstance.Unminimize(Handle);
        }

        BringToFront();
        (dialog ?? this).Activate();
    }

    private void OnFormClosing(object? sender, FormClosingEventArgs e)
    {
        if (!_exiting && e.CloseReason == CloseReason.UserClosing)
        {
            e.Cancel = true;
            Hide();
            if (!_trayHintShown)
            {
                _trayHintShown = true;
                _tray.ShowBalloonTip(
                    3000,
                    "Palantirmk",
                    "Программа продолжает работать. Открыть её можно значком в трее.",
                    ToolTipIcon.Info);
            }
        }
    }

    private void ExitProgram()
    {
        _exiting = true;
        Close();
        Application.Exit();
    }
}
