; Windows installer for Sensei.
;
; The portable .exe is fine for someone who wants a portable .exe. Everyone else
; expects an installer: something that puts the program somewhere sensible, adds
; a Start-menu entry, offers to start with Windows, and uninstalls cleanly.
;
; Two choices worth writing down.
;
; It installs per-user, into %LOCALAPPDATA%, and asks for no administrator
; rights. Sensei listens on loopback and edits files in the user's own home
; directory; nothing it does needs the machine. Requesting elevation for that
; would be asking for a privilege in order not to use it.
;
; The uninstaller runs `setup-tools --undo` first. Sensei writes its address
; into other programs' configuration, and leaving those pointing at a gateway
; that no longer exists would break Claude Code, Cursor and the rest with a
; "connection refused" that never mentions Sensei.
;
; It installs the folder build, not the one-file executable: one process,
; instead of a bootloader that unpacks Python on every start and then polls the
; real program ten times a second for as long as it runs.
;
;   set SENSEI_BUNDLE=onedir
;   pyinstaller packaging\sensei.spec --noconfirm --distpath dist-dir
;   iscc packaging\sensei.iss /DAppVersion=0.3.3 /DSourceDir=..\dist-dir\sensei

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
; Relative to this file, i.e. to packaging/ — so the defaults have to climb out
; of it. They read `dist-app\...` and resolved to `packaging\dist-app\...`,
; which exists nowhere, and the Windows installer job failed on a missing file.
#ifndef SourceDir
  #define SourceDir "..\dist-dir\sensei"
#endif

; The folder with Python and the libraries carries the version in its name (see
; sensei.spec), so an update adds one instead of overwriting the one that open
; sessions are running from. Its name is read from the build rather than put
; together from AppVersion: sensei.exe has the name compiled in.
#define LibSearch FindFirst(AddBackslash(SourcePath) + SourceDir + "\_internal-*", faDirectory)
#if !LibSearch
  #define LibSearch FindFirst(SourceDir + "\_internal-*", faDirectory)
#endif
#if !LibSearch
  #error No _internal-<version> folder in SourceDir. Build it with SENSEI_BUNDLE=onedir.
#endif
#define Library FindGetFileName(LibSearch)
#expr FindClose(LibSearch)

#define AppName "Sensei"
#define AppPublisher "SenseiIssei"
#define AppUrl "https://github.com/SenseiIssei/Sensei"

[Setup]
AppId={{8F3B1C42-5A7E-4D9E-9C21-6B0E7A4D2F18}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputBaseFilename=sensei-setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Per-user: nothing here needs the machine, so nothing here asks for it.
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\sensei.exe
SetupIconFile=sensei.ico
; Every open Claude Code, Cursor or Codex session has its own `sensei-mcp`
; running from this folder, and Claude Code does not start a lost one again by
; itself. `CloseApplications=force` ended all of them on every update.
; Nothing needs closing: see "Updating while Sensei is in use" in [Code].
CloseApplications=no
; The PATH entry below takes effect in new terminals without signing out.
ChangesEnvironment=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "startup"; Description: "Start Sensei when I sign in (runs in the system tray)"; GroupDescription: "Startup"
Name: "wiretools"; Description: "Connect the AI tools already on this machine"; GroupDescription: "Setup"

[Files]
; Two binaries from one codebase, the `python.exe` / `pythonw.exe` convention.
; `sensei.exe` has a console and is what you type commands into; `senseiw.exe`
; has none and is what every shortcut points at, so nothing the user clicks
; ever puts a black rectangle on their desktop.
; Both sit in one folder with _internal-<version>\, the Python and libraries
; they share. The libraries come first and the two programs last: whatever
; starts in between still finds the old program with its old libraries.
Source: "{#SourceDir}\{#Library}\*"; DestDir: "{app}\{#Library}"; Check: LibraryIsFree; \
  Flags: ignoreversion recursesubdirs createallsubdirs
; The program once more, next to its libraries, under a name no update replaces.
; A running sensei.exe loads the rest of its code from here (launcher.py).
Source: "{#SourceDir}\sensei.exe"; DestDir: "{app}\{#Library}"; DestName: "sensei.bundle"; \
  Check: LibraryIsFree; Flags: ignoreversion
Source: "{#SourceDir}\sensei.exe"; DestDir: "{app}"; BeforeInstall: MoveAside('sensei.exe'); Flags: ignoreversion
Source: "{#SourceDir}\senseiw.exe"; DestDir: "{app}"; BeforeInstall: MoveAside('senseiw.exe'); Flags: ignoreversion
; What editors start and keep open for as long as a session is: it waits for a
; tool call in about 1 MB and only then starts sensei.exe.
Source: "{#SourceDir}\sensei-mcp.exe"; DestDir: "{app}"; BeforeInstall: MoveAside('sensei-mcp.exe'); Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; Every shortcut is the windowed binary with no arguments, which defaults to the
; tray. A shortcut that opens a console and holds it is not what someone
; clicking "Sensei" wants, and a server with neither console nor icon can only
; be stopped in Task Manager.
Name: "{group}\{#AppName}"; Filename: "{app}\senseiw.exe"; WorkingDir: "{app}"
Name: "{group}\Sensei Dashboard"; Filename: "http://localhost:7000/app/"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\senseiw.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\senseiw.exe"; Parameters: "tray --no-browser"; WorkingDir: "{app}"; Tasks: startup

[Run]
; Wiring happens before the first launch so the tools are already routed when
; the server comes up. `--dry-run` is not offered here: the checkbox above is
; the consent, and `setup-tools --undo` is the way back.
;
; `--from-installer` respects an earlier "Disconnect everything" and an earlier
; per-tool disconnect: `sensei update` re-runs this installer silently with the
; tasks it remembers, and that must not undo a decision made since.
Filename: "{app}\sensei.exe"; Parameters: "setup-tools --from-installer"; WorkingDir: "{app}"; \
  StatusMsg: "Connecting your AI tools..."; Flags: runhidden waituntilterminated; Tasks: wiretools
; Unticked, the answer has to outlive the installer. The tray started below
; runs a background scan that connects newly found tools, and without this it
; connected all of them thirty seconds after being told not to. Before the tray
; starts, so there is no window in which it can.
;
; Someone unticking the box in the wizard has just said no, and that overrides
; an earlier yes. A silent run is `sensei update` replaying the tasks it
; remembers, and must not override a "Connect everything" chosen since, so
; only that run uses `--if-unset`.
Filename: "{app}\sensei.exe"; Parameters: "setup-tools --auto off"; WorkingDir: "{app}"; \
  Flags: runhidden waituntilterminated; Tasks: not wiretools; Check: not WizardSilent
Filename: "{app}\sensei.exe"; Parameters: "setup-tools --auto off --if-unset"; WorkingDir: "{app}"; \
  Flags: runhidden waituntilterminated; Tasks: not wiretools; Check: WizardSilent
Filename: "{app}\senseiw.exe"; WorkingDir: "{app}"; \
  Description: "Start Sensei now"; Flags: nowait postinstall skipifsilent
; A silent run is an update from `sensei update`: bring the tray back.
Filename: "{app}\senseiw.exe"; Parameters: "tray --no-browser"; WorkingDir: "{app}"; \
  Flags: nowait; Check: WizardSilent

[UninstallRun]
; `sensei autostart on` writes a Run key the installer did not create.
Filename: "{app}\sensei.exe"; Parameters: "autostart off"; WorkingDir: "{app}"; \
  RunOnceId: "AutostartOff"; Flags: runhidden waituntilterminated
; Put the other tools back before removing the binary they point at. Runs first
; because after the files are gone there is nothing left to run it with.
; `--forget`: uninstalling is not a decision about any one tool, so a later
; reinstall should connect them again rather than remember them as refused.
Filename: "{app}\sensei.exe"; Parameters: "setup-tools --undo --forget"; WorkingDir: "{app}"; \
  RunOnceId: "UnwireTools"; Flags: runhidden waituntilterminated

[UninstallDelete]
; The installer does not create these; the program does, next to itself.
Type: filesandordirs; Name: "{app}\.sensei_cache"
Type: filesandordirs; Name: "{app}\.sensei_sessions"
Type: filesandordirs; Name: "{app}\.sensei_memory"
Type: files; Name: "{app}\.sensei_savings.db*"
Type: files; Name: "{app}\.sensei_audit.jsonl"
Type: files; Name: "{app}\sensei.log"
Type: files; Name: "{app}\sensei-error.log"
; Versions that were still in use at the last update.
Type: filesandordirs; Name: "{app}\_internal*"
Type: files; Name: "{app}\*.exe.old*"
Type: dirifempty; Name: "{app}"

[Registry]
; `sensei` on PATH for this user, so `sensei doctor` and `sensei update` work in
; any new terminal. Per-user (HKCU) like everything else here; removed again by
; the [Code] below on uninstall.
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; \
  ValueData: "{olddata};{app}"; Check: NeedsAddPath(ExpandConstant('{app}'))

[Code]
// Updating while Sensei is in use.
//
// Windows does not let a running program be deleted or overwritten, but it does
// let it be renamed. So the old sensei.exe is moved aside, the new one takes its
// name, and the new libraries go into a folder of their own. Open sessions keep
// running the version they started with; every new one gets the new version,
// under the same path as before. Old files are removed by the first update that
// finds them unused.

var
  LibraryBusy: Boolean;

// A DLL that some process has loaded cannot be opened for writing.
function InUse(Dir: String): Boolean;
var
  Found: TFindRec;
  Dll: TFileStream;
begin
  Result := False;
  if FindFirst(Dir + '\python3*.dll', Found) then
  try
    repeat
      try
        Dll := TFileStream.Create(Dir + '\' + Found.Name, fmOpenReadWrite or fmShareDenyNone);
        Dll.Free;
      except
        Result := True;
      end;
    until Result or not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

// False when this very version is installed again while it is running: its
// libraries are in use, and the same ones already.
function LibraryIsFree: Boolean;
begin
  Result := not LibraryBusy;
end;

procedure MoveAside(Name: String);
var
  Path: String;
  I: Integer;
begin
  Path := ExpandConstant('{app}\') + Name;
  if not FileExists(Path) then
    exit;
  I := 1;
  while FileExists(Path + '.old' + IntToStr(I)) do
    I := I + 1;
  RenameFile(Path, Path + '.old' + IntToStr(I));
end;

procedure RemoveUnusedVersions;
var
  App: String;
  Found: TFindRec;
begin
  App := ExpandConstant('{app}\');
  if FindFirst(App + '*.exe.old*', Found) then
  try
    repeat
      DeleteFile(App + Found.Name);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
  if FindFirst(App + '_internal*', Found) then
  try
    repeat
      if (CompareText(Found.Name, '{#Library}') <> 0) and not InUse(App + Found.Name) then
        DelTree(App + Found.Name, True, True, True);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

// The tray is the gateway every tool talks to, so it has to move to the new
// version now; the [Run] entry for silent installs starts it again. Only the
// one from this folder: another copy of Sensei is none of this installer's
// business, and `taskkill /IM` cannot tell them apart. That is the fallback for
// a machine where WMI does not answer.
procedure StopTray;
var
  Locator, Service, Trays: Variant;
  Path: String;
  I, Code: Integer;
begin
  Path := ExpandConstant('{app}\senseiw.exe');
  StringChangeEx(Path, '\', '\\', True);
  StringChangeEx(Path, '''', '\''', True);
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    Trays := Service.ExecQuery('SELECT * FROM Win32_Process WHERE ExecutablePath = ''' + Path + '''');
    for I := 0 to Trays.Count - 1 do
      Trays.ItemIndex(I).Terminate;
    // The port and the files are released a moment after the process is gone.
    if Trays.Count > 0 then
      Sleep(1000);
  except
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM senseiw.exe /F', '', SW_HIDE,
      ewWaitUntilTerminated, Code);
    Sleep(1000);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopTray;
  LibraryBusy := InUse(ExpandConstant('{app}\{#Library}'));
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    RemoveUnusedVersions;
end;

function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Paths) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') = 0;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Paths, Dir: string;
  P: Integer;
begin
  // Windows will not delete a senseiw.exe that is running.
  if CurUninstallStep = usUninstall then
    StopTray;
  if CurUninstallStep <> usPostUninstall then
    exit;
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Paths) then
    exit;
  Dir := ExpandConstant('{app}');
  P := Pos(';' + Uppercase(Dir), Uppercase(Paths));
  if P > 0 then
  begin
    Delete(Paths, P, Length(Dir) + 1);
    RegWriteExpandStringValue(HKCU, 'Environment', 'Path', Paths);
  end;
end;
