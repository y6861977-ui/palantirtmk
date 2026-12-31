namespace Palantirmk.Client;

/// <summary>First-run dialog: asks for the server address and checks the connection.</summary>
public sealed class SetupForm : Form
{
    private readonly TextBox _addressBox;
    private readonly Button _checkButton;
    private readonly Button _saveButton;
    private readonly Label _statusLabel;
    private ProbeResult? _probe;
    private string? _probedUrl;
    private bool _busy;

    public ClientConfig Result { get; }

    public SetupForm(ClientConfig current)
    {
        Result = current.Clone();

        Text = "Palantirmk — адрес сервера";
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        StartPosition = FormStartPosition.CenterParent;
        ClientSize = new Size(560, 290);
        BackColor = Color.FromArgb(244, 246, 248);
        Font = new Font("Segoe UI", 9.75f);
        try
        {
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;
        }
        catch (ArgumentException)
        {
        }

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 5,
            Padding = new Padding(18, 14, 18, 14),
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));

        var title = new Label
        {
            Text = "Адрес сервера видеонаблюдения",
            AutoSize = true,
            Font = new Font("Segoe UI", 12f, FontStyle.Bold),
            ForeColor = Color.FromArgb(29, 39, 51),
            Margin = new Padding(0, 0, 0, 6),
        };
        var hint = new Label
        {
            Text = "Введите IP-адрес мини-ПК в сети (например, 192.168.1.50) или полный адрес сервера.",
            AutoSize = true,
            MaximumSize = new Size(510, 0),
            ForeColor = Color.FromArgb(106, 118, 134),
            Margin = new Padding(0, 0, 0, 8),
        };
        _addressBox = new TextBox
        {
            Dock = DockStyle.Fill,
            Text = DisplayAddress(current.ServerUrl),
            Margin = new Padding(0, 0, 0, 8),
        };
        _statusLabel = new Label
        {
            Dock = DockStyle.Fill,
            AutoSize = false,
            ForeColor = Color.FromArgb(106, 118, 134),
            Margin = new Padding(0, 0, 0, 8),
        };

        var buttons = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            AutoSize = true,
            FlowDirection = FlowDirection.RightToLeft,
            WrapContents = false,
            Margin = new Padding(0),
        };
        _saveButton = new Button
        {
            Text = "Сохранить и подключиться",
            AutoSize = true,
            Enabled = false,
            Padding = new Padding(10, 4, 10, 4),
            Margin = new Padding(6, 0, 0, 0),
        };
        _checkButton = new Button
        {
            Text = "Проверить связь",
            AutoSize = true,
            Padding = new Padding(10, 4, 10, 4),
            Margin = new Padding(6, 0, 0, 0),
        };
        var cancelButton = new Button
        {
            Text = "Отмена",
            AutoSize = true,
            Padding = new Padding(10, 4, 10, 4),
            Margin = new Padding(6, 0, 0, 0),
        };
        buttons.Controls.Add(_saveButton);
        buttons.Controls.Add(_checkButton);
        buttons.Controls.Add(cancelButton);

        layout.Controls.Add(title, 0, 0);
        layout.Controls.Add(hint, 0, 1);
        layout.Controls.Add(_addressBox, 0, 2);
        layout.Controls.Add(_statusLabel, 0, 3);
        layout.Controls.Add(buttons, 0, 4);
        Controls.Add(layout);

        _addressBox.TextChanged += (_, _) =>
        {
            if (_busy)
            {
                return;
            }

            _probe = null;
            _probedUrl = null;
            _saveButton.Enabled = false;
            _statusLabel.Text = "";
        };
        _addressBox.KeyDown += async (_, e) =>
        {
            if (e.KeyCode == Keys.Enter)
            {
                e.SuppressKeyPress = true;
                await CheckAsync();
            }
        };
        _checkButton.Click += async (_, _) => await CheckAsync();
        _saveButton.Click += async (_, _) => await SaveAsync();
        cancelButton.Click += (_, _) =>
        {
            DialogResult = DialogResult.Cancel;
            Close();
        };
        Shown += (_, _) =>
        {
            _addressBox.SelectAll();
            _addressBox.Focus();
        };
    }

    private static string DisplayAddress(string url)
    {
        if (string.IsNullOrWhiteSpace(url))
        {
            return "";
        }

        return Uri.TryCreate(url, UriKind.Absolute, out var uri) ? uri.Authority : url;
    }

    private static string ShortFingerprint(string fingerprint) =>
        fingerprint.Length <= 16 ? fingerprint : $"{fingerprint[..8]}…{fingerprint[^8..]}";

    private void SetBusy(bool busy)
    {
        _busy = busy;
        _addressBox.Enabled = !busy;
        _checkButton.Enabled = !busy;
        _saveButton.Enabled = !busy && _probe is not null;
    }

    private void SetStatus(string text, bool error)
    {
        _statusLabel.ForeColor = error
            ? Color.FromArgb(197, 59, 59)
            : Color.FromArgb(46, 125, 91);
        _statusLabel.Text = text;
    }

    private async Task<bool> CheckAsync()
    {
        if (_busy)
        {
            return false;
        }

        var url = ServerProbe.NormalizeServerUrl(_addressBox.Text);
        if (url is null)
        {
            SetStatus("Введите адрес, например 192.168.1.50", true);
            return false;
        }

        SetBusy(true);
        try
        {
            var result = await ServerProbe.ProbeAsync(url);
            if (result.Ok && result.CertificateSha256 is not null)
            {
                _probe = result;
                _probedUrl = url;
                SetStatus(
                    $"Сервер отвечает. Отпечаток сертификата: {ShortFingerprint(result.CertificateSha256)}",
                    false);
                return true;
            }

            _probe = null;
            _probedUrl = null;
            SetStatus(result.Message, true);
            return false;
        }
        finally
        {
            SetBusy(false);
        }
    }

    private async Task SaveAsync()
    {
        if (_busy)
        {
            return;
        }

        var url = ServerProbe.NormalizeServerUrl(_addressBox.Text);
        if (url is null)
        {
            SetStatus("Введите адрес, например 192.168.1.50", true);
            return;
        }

        if (_probe is null || _probedUrl != url)
        {
            if (!await CheckAsync())
            {
                return;
            }
        }

        Result.ServerUrl = url;
        Result.CertificateSha256 = _probe!.CertificateSha256!;
        DialogResult = DialogResult.OK;
        Close();
    }
}
