# Palantirmk Windows client

Thin desktop window for an operator computer. It shows the Palantirmk server web
interface (the same React UI as in the browser) inside a native Windows window
with WebView2. The server, database and recording stay on the mini-PC.

## Requirements

- .NET 10 SDK (build computer only).
- Windows 10/11 x64 on the operator computer.
- Microsoft Edge WebView2 Runtime on the operator computer. It is already
  present with Edge on most Windows 10/11 machines. When missing, install it
  offline from the Palantirmk installation kit.

## Build and run (development)

```sh
dotnet build desktop/Palantirmk.Client/Palantirmk.Client.csproj -c Release
```

Self-contained single-file publish (no .NET needed on the operator computer):

```sh
dotnet publish desktop/Palantirmk.Client/Palantirmk.Client.csproj -c Release \
  -r win-x64 --self-contained true \
  -p:PublishSingleFile=true -p:EnableCompressionInSingleFile=true \
  -o desktop/Palantirmk.Client/bin/publish
```

The result is `bin/publish/Palantirmk.Client.exe` (about 50 MB) with
`WebView2Loader.dll` next to it. Start the exe with `--devtools` to open the
WebView2 developer tools for debugging.

## Tests

```sh
dotnet test desktop/Palantirmk.Client.Tests
```

They cover the allowed addresses, the meaning of a failed navigation and the names
the installer uses to close a running client. They need Windows; CI runs them on
changes in `desktop/` and `installer/client/`.

## How it behaves

- First run shows the "Адрес сервера" dialog. Enter the mini-PC address (for
  example `192.168.1.50`); the client adds `https://` and port `8971`, checks
  that the server answers and remembers the SHA-256 fingerprint of its
  self-signed certificate in `%APPDATA%\Palantirmk\client.json`.
- Later runs open the saved address right away and trust only that certificate.
  If the certificate changes, the client shows an explanation and asks to
  confirm the new address through the setup dialog.
- The tray icon has: open the window, server address, start with Windows, exit.
  Closing the window hides it to the tray.
- F11 toggles full screen, Esc leaves full screen. Web content full screen
  (camera full screen button) also takes the whole monitor.
- Downloads (exported video) open the standard "Save as" dialog.
- Only the configured server (same scheme, host and port) opens inside the
  window; this covers links, new windows, redirects and frames. Other http and
  https sites open in the default browser, every other scheme (`file:`, `ms-*`,
  ...) is blocked.
- Starting the program again shows the window that already runs, also from the
  tray.
- All WebView2 permission requests (camera, microphone, notifications) are
  denied: the client is a viewer, not a capture device.

## Files

- `Program.cs` — single-instance start.
- `RunningInstance.cs` — shows the running window on a second start.
- `NavigationPolicy.cs` — allowed addresses and navigation errors.
- `ExternalBrowser.cs` — opens other sites in the default browser.
- `MainForm.cs` — window, WebView2, tray, error panel, downloads, full screen.
- `SetupForm.cs` — server address dialog with connection check.
- `ServerProbe.cs` — address normalization and connection probe.
- `ClientConfig.cs` — `%APPDATA%\Palantirmk\client.json`.
- `AutoStart.cs` — HKCU Run registry value.
- `Assets/app.ico` — application icon.

## Open items

- Offline WebView2 runtime in the USB kit.
- Full test pass with real cameras (live, archive, export, rights).
- Code signing decision with the customer.
