# Palantirmk Windows client installer

Builds `PalantirmkClient-Setup-<version>.exe` with Inno Setup 6 and the
self-contained publish of `desktop/Palantirmk.Client`.

## On the build computer

Needs .NET 10 SDK and Inno Setup 6 (`ISCC.exe`, installed per-user by
`winget install JRSoftware.InnoSetup`).

```sh
installer/client/build-client.sh 0.1.0
```

Result: `installer/client/dist/PalantirmkClient-Setup-0.1.0.exe`.

The installer:
- installs to `C:\Program Files\Palantirmk` for all users (needs administrator);
  an operator without administrator rights can choose to install only for the
  current user, then the program goes to `%LOCALAPPDATA%\Programs\Palantirmk`;
- adds Start Menu and Desktop shortcuts;
- registers an uninstaller;
- asks Windows to close a running Palantirmk window through the
  `AppMutex=Palantirmk.Client.SingleInstance` guard.

## On the customer computer

1. Run `PalantirmkClient-Setup-<version>.exe` and confirm the administrator
   prompt.
2. Start Palantirmk from the shortcut.
3. Enter the mini-PC address (for example `192.168.1.50`), press
   "Проверить связь", then "Сохранить и подключиться".

The kit for the installer person carries this exe in `client/` (see
`installer/offline/build-kit.sh --client-exe ...`). When a target computer has
no Microsoft Edge WebView2 Runtime, install the offline WebView2 runtime from
the kit first.

## Uninstall

Windows Settings -> Apps -> Palantirmk -> Uninstall, or run the uninstaller from
the program folder. Removes the program, shortcuts, the uninstall entry and the
autostart value in HKCU Run. User settings (`%APPDATA%\Palantirmk\client.json`)
and the WebView2 cache (`%LOCALAPPDATA%\Palantirmk\WebView2`) stay, so a reinstall
keeps the server address; delete those folders by hand for a full cleanup.
