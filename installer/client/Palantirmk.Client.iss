; Inno Setup script for the Palantirmk Windows client.
; Build with build-client.sh (it publishes the program first and passes the version).

#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif

#define MyAppName "Palantirmk"
#define MyAppPriority "Palantirmk"
#define MyAppExeName "Palantirmk.Client.exe"
#define PublishDir "..\..\desktop\Palantirmk.Client\bin\publish"

[Setup]
AppId={{8F4D3E8B-6A0F-4C57-9C0B-7C2F6B0E3B41}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPriority}
DefaultDirName={autopf}\Palantirmk
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=dist
OutputBaseFilename=PalantirmkClient-Setup-{#MyAppVersion}
SetupIconFile=..\..\desktop\Palantirmk.Client\Assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; A running client is closed by CloseRunningClient below. AppMutex would only show
; "close the program" and wait for a click, even in a silent install, and the
; operator sees no window to close when the client sits in the tray.
CloseApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#PublishDir}\*"; DestDir: "{app}"; Excludes: "*.xml,*.pdb"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; The app writes autostart to HKCU Run; the uninstaller must not leave it pointing
; at a removed exe. ValueType none creates nothing at install time.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Palantirmk"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Code]
const
  { Both values are the same as in desktop/Palantirmk.Client/RunningInstance.cs. }
  ClientMutex = 'Palantirmk.Client.SingleInstance';
  ClientWindowTitle = 'Palantirmk — Видеонаблюдение';
  WM_QUERYENDSESSION = $0011;
  WM_ENDSESSION = $0016;
  ENDSESSION_CLOSEAPP = 1;
  CloseTimeoutMs = 20000;
  CloseStepMs = 250;

{ Windows refuses write access to the exe of a running program. This also finds a
  copy started by another Windows user, whose mutex and window are not visible. }
function ClientFileInUse(): Boolean;
var
  FileName: String;
  Stream: TFileStream;
begin
  Result := False;
  FileName := ExpandConstant('{app}\{#MyAppExeName}');
  if not FileExists(FileName) then
    Exit;
  try
    Stream := TFileStream.Create(FileName, fmOpenReadWrite or fmShareDenyNone);
    Stream.Free;
  except
    Result := True;
  end;
end;

function ClientRunning(): Boolean;
begin
  Result := CheckForMutexes(ClientMutex) or ClientFileInUse();
end;

{ Asks the client to exit and waits for it. The client answers WM_CLOSE by hiding
  to the tray, so it gets what Windows itself sends to close programs for an update.
  Version 0.1.0 understands this too. }
function CloseRunningClient(): Boolean;
var
  Waited: Integer;
  Window: HWND;
begin
  Waited := 0;
  while ClientRunning() and (Waited < CloseTimeoutMs) do
  begin
    if Waited mod 2000 = 0 then
    begin
      Window := FindWindowByWindowName(ClientWindowTitle);
      if Window <> 0 then
      begin
        Log('Asking the running client to close');
        PostMessage(Window, WM_QUERYENDSESSION, 0, ENDSESSION_CLOSEAPP);
        PostMessage(Window, WM_ENDSESSION, 1, ENDSESSION_CLOSEAPP);
      end;
    end;
    Sleep(CloseStepMs);
    Waited := Waited + CloseStepMs;
  end;
  Result := not ClientRunning();
  if Result then
    Log('The client is not running')
  else
    Log('The client is still running, giving up');
end;

function StillRunningMessage(): String;
begin
  if ActiveLanguage() = 'russian' then
    Result := 'Не удалось закрыть программу Palantirmk. Закройте её сами: значок в трее, '
      + 'пункт «Выход». Если за этим компьютером работает ещё один пользователь Windows, '
      + 'программу нужно закрыть и у него. Затем повторите.'
  else
    Result := 'Palantirmk is still running and could not be closed. Close it yourself: '
      + 'tray icon, Exit. If another Windows user is signed in on this computer, close it '
      + 'there too. Then try again.';
end;

{ A text returned from here is shown on the page and stops the install. A silent
  install would show it in a message box and wait for a click, so it stops at once:
  the reason goes to the log and the exit code is not zero. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if CloseRunningClient() then
    Result := ''
  else
  begin
    Result := StillRunningMessage();
    if WizardSilent() then
    begin
      Log(Result);
      Abort();
    end;
  end;
end;

{ Runs before the uninstaller's own AppMutex check. A computer that once had version
  0.1.0 keeps that check in its uninstall log even after an update. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usAppMutexCheck) and not CloseRunningClient() then
  begin
    Log(StillRunningMessage());
    if not UninstallSilent() then
      MsgBox(StillRunningMessage(), mbError, MB_OK);
    Abort();
  end;
end;
