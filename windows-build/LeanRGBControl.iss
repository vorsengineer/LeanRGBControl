; Inno Setup script of the LeanRGBControl setup: a per-user install, never elevated.
;
; Compiled only by build.py, which passes the version, the project's address and the built folder:
;   ISCC.exe /DAppVersion=<version> /DAppURL=<project address> /DSourceDir=<built LeanRGBControl folder>
;            /O<dist> LeanRGBControl.iss
; The script holds no version or address of its own and stops without either.
;
; AppId is fixed for good: setup finds an earlier install by it (upgrade), and the uninstall key
; {AppId}_is1 under HKCU carries it. Never change it.

#ifndef AppVersion
  #error AppVersion is not set: build.py passes /DAppVersion=
#endif
#ifndef AppURL
  #error AppURL is not set: build.py passes /DAppURL= (the project's address)
#endif
#ifndef SourceDir
  #error SourceDir is not set: build.py passes /DSourceDir= (the built LeanRGBControl folder)
#endif

[Setup]
AppId={{5AFC9B6E-D0B8-4C5E-A0EC-12B03E866F85}
AppName=LeanRGBControl
AppVersion={#AppVersion}
AppVerName=LeanRGBControl {#AppVersion}
AppPublisher=LeanRGBControl
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
AppCopyright=Copyright (c) 2026 The LeanRGBControl contributors
VersionInfoVersion={#AppVersion}
VersionInfoProductVersion={#AppVersion}
VersionInfoCompany=LeanRGBControl
VersionInfoDescription=LeanRGBControl
VersionInfoProductName=LeanRGBControl
VersionInfoCopyright=Copyright (c) 2026 The LeanRGBControl contributors
; Per user: never asks for elevation, and offers no dialog to install for all users.
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; {autopf} is %LOCALAPPDATA%\Programs for a per-user install. The folder is fixed: no folder page,
; no folder remembered from an earlier install, and PrepareToInstall refuses any other folder (a
; /DIR= switch), so that the deletes below only ever act on this folder.
DefaultDirName={autopf}\LeanRGBControl
DisableDirPage=yes
UsePreviousAppDir=no
DisableProgramGroupPage=yes
; The tray app and every running command of the command-line program hold one of these names.
AppMutex=Local\LeanRGBControl-instance,Local\LeanRGBControl-command
; Windows' Restart Manager would close the app's hidden window in a way it was never tried with;
; the app is quit from its tray icon instead.
CloseApplications=no
RestartApplications=no
SetupIconFile=..\assets\LeanRGBControl.ico
UninstallDisplayIcon={app}\LeanRGBControl.exe
UninstallDisplayName=LeanRGBControl
OutputBaseFilename=LeanRGBControl-{#AppVersion}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupAppRunningError=A copy of LeanRGBControl is running. Right-click its tray icon and click Quit (or wait for the command-line program to finish), then click OK.
UninstallAppRunningError=A copy of LeanRGBControl is running. Right-click its tray icon and click Quit (or wait for the command-line program to finish), then click OK.

[Tasks]
Name: "startwithwindows"; Description: "Start LeanRGBControl when I sign in to Windows"; Check: not IsUpgrade

[InstallDelete]
; First, on an upgrade: no file of the older build stays behind (a replaced pystray is replaced too).
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\LeanRGBControl"; Filename: "{app}\LeanRGBControl.exe"; WorkingDir: "{app}"; AppUserModelID: "LeanRGBControl.Tray"

[Run]
; Neither entry runs in a silent install, where a message box of the program would wait for ever:
; a silent install leaves Start with Windows off, and the user ticks it in the window.
Filename: "{app}\LeanRGBControl.exe"; Parameters: "autostart on"; StatusMsg: "Setting LeanRGBControl to start when you sign in..."; Tasks: startwithwindows; Flags: waituntilterminated skipifsilent
Filename: "{app}\LeanRGBControl.exe"; Description: "Start LeanRGBControl now"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  ApprovedKey = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run';
  RunValue = 'LeanRGBControl';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{5AFC9B6E-D0B8-4C5E-A0EC-12B03E866F85}_is1';

// An upgrade: this AppId's uninstall key exists for this account.
function IsUpgrade: Boolean;
begin
  Result := RegKeyExists(HKCU, UninstallKey);
end;

// Refuses an elevated setup. No constant is expanded here: the help does not say which are known
// this early; the folder is checked in PrepareToInstall.
function InitializeSetup: Boolean;
begin
  Result := False;
  if IsAdmin then
  begin
    SuppressibleMsgBox('Run the setup without ''Run as administrator''. LeanRGBControl installs for your own account.', mbError, MB_OK, IDOK);
    Exit;
  end;
  Result := True;
end;

// Runs on the Preparing to Install page, after the folder is known and before anything is
// installed or deleted. Refuses any folder but the fixed one (a /DIR= switch), and a folder too
// long for the app's paths. A non-empty result stops setup with that text.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Folder: String;
begin
  Result := '';
  Folder := ExpandConstant('{app}');
  if CompareText(Folder, ExpandConstant('{autopf}\LeanRGBControl')) <> 0 then
  begin
    Result := 'LeanRGBControl installs into its own folder in your account; use the zip for another folder.';
    Exit;
  end;
  if Length(Folder) > 150 then
  begin
    Result := 'LeanRGBControl would be installed in ' + Folder + ', which is longer than 150 characters. Use the zip instead, extracted into a shorter folder.';
    Exit;
  end;
end;

// Deletes the Run value only when it starts this installed copy, and then Task Manager's on/off
// mark of the same name. A value that names another copy (a zip) is left alone.
procedure RemoveOwnRunValue;
var
  Command: String;
begin
  if RegQueryStringValue(HKCU, RunKey, RunValue, Command) then
  begin
    if CompareText(Command, '"' + ExpandConstant('{app}\LeanRGBControl.exe') + '" tray') = 0 then
    begin
      RegDeleteValue(HKCU, RunKey, RunValue);
      RegDeleteValue(HKCU, ApprovedKey, RunValue);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Settings: String;
begin
  if CurUninstallStep = usUninstall then
    RemoveOwnRunValue
  else if CurUninstallStep = usPostUninstall then
  begin
    // The settings folder may hold the only copy of a keyboard effect: asked, default No; a
    // silent uninstall keeps it.
    Settings := ExpandConstant('{localappdata}\LeanRGBControl');
    if (not UninstallSilent) and DirExists(Settings) then
    begin
      if SuppressibleMsgBox('Also delete your settings, log and saved keyboard effects in %LOCALAPPDATA%\LeanRGBControl?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        DelTree(Settings, True, True, True);
    end;
  end;
end;
