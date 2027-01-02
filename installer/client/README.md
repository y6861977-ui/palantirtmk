# Palantirmk Windows client installer

Builds `PalantirmkClient-Setup-<version>.exe` with Inno Setup 6 and the
self-contained publish of `desktop/Palantirmk.Client`.

## On the build computer

Needs .NET 10 SDK and Inno Setup 6 (`ISCC.exe`, installed per-user by
`winget install JRSoftware.InnoSetup`).

```sh
installer/client/build-client.sh 0.1.0
```

Works in plain Git Bash, no extra variables needed. `DOTNET` and `ISCC` may point
to portable copies of the tools.

Result: `installer/client/dist/PalantirmkClient-Setup-0.1.0.exe`.

The installer:
- installs to `C:\Program Files\Palantirmk` for all users (needs administrator);
  an operator without administrator rights can choose to install only for the
  current user, then the program goes to `%LOCALAPPDATA%\Programs\Palantirmk`;
- adds Start Menu and Desktop shortcuts;
- registers an uninstaller;
- closes a running Palantirmk by itself, also when it sits in the tray. This works
  for an update over version 0.1.0 too. When the program does not close within 20
  seconds (it hangs, or another Windows user runs it), nothing is changed and the
  installer says so.

## Silent update

```bat
PalantirmkClient-Setup-<version>.exe /VERYSILENT /NORESTART /CURRENTUSER /LOG=update.log
```

Exit code 0 means the update is installed. When a running client cannot be closed,
the code is not zero and the reason is in the log; no message box waits for a click.
The program is not started again after a silent update. The uninstaller
(`unins000.exe /VERYSILENT`) follows the same rules.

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
