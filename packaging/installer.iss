; Inno Setup script (6.3 or newer). Build the app with PyInstaller first, then:
;
;     ISCC.exe packaging\installer.iss
;
; Result: dist\AutoApplyStudio-Setup.exe. Paths below are relative to this file.

#ifndef AppVersion
  #define AppVersion "0.3.0"
#endif
#define AppName "AutoApply Studio"
#define AppExe "AutoApplyStudio.exe"

[Setup]
; Never change AppId: it is how an upgrade finds the installed version.
AppId={{7C1E5A52-3B0F-4D0B-9A7E-5C2B8F64D1A3}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=AutoApply Studio project
AppPublisherURL=https://autoapply-studio.surge.sh
VersionInfoVersion={#AppVersion}
; Per user, no administrator rights: {autopf} is then %LOCALAPPDATA%\Programs.
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 1809, the oldest version Qt 6 runs on.
MinVersion=10.0.17763
LicenseFile=INSTALLER_README.txt
OutputDir=..\dist
OutputBaseFilename=AutoApplyStudio-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Libraries of an older version must not mix with the new ones. User data is elsewhere.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\AutoApplyStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "INSTALLER_README.txt"; DestDir: "{app}"; DestName: "README.txt"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; The downloaded browser only. Profile, answers and logins stay until the user deletes them.
Type: filesandordirs; Name: "{localappdata}\AutoApplyStudio\playwright-browsers"

[Code]
const
  VCRedistUrl = 'https://aka.ms/vs/17/release/vc_redist.x64.exe';

// PyInstaller normally puts the runtime next to the app, so this is false on nearly every PC.
function VCRuntimeMissing: Boolean;
var
  Installed: Cardinal;
begin
  Result := False;
  if FileExists(ExpandConstant('{app}\_internal\vcruntime140.dll')) and
     FileExists(ExpandConstant('{app}\_internal\vcruntime140_1.dll')) then
    Exit;
  if RegQueryDWordValue(HKLM64, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64',
                        'Installed', Installed) and (Installed = 1) then
    Exit;
  Result := True;
end;

// Microsoft's package installs for all users, so Windows asks for permission for this step.
procedure InstallVCRuntime;
var
  ResultCode: Integer;
  Done: Boolean;
begin
  Done := False;
  try
    DownloadTemporaryFile(VCRedistUrl, 'vc_redist.x64.exe', '', nil);
    Done := ShellExec('runas', ExpandConstant('{tmp}\vc_redist.x64.exe'),
                      '/install /passive /norestart', '', SW_SHOWNORMAL,
                      ewWaitUntilTerminated, ResultCode);
    // 1638: a newer version is already there. 3010: installed, restart needed.
    Done := Done and ((ResultCode = 0) or (ResultCode = 1638) or (ResultCode = 3010));
  except
    Log('VC runtime: ' + GetExceptionMessage);
  end;
  if not Done then
    SuppressibleMsgBox('The Microsoft Visual C++ runtime could not be installed. If the app ' +
                       'does not start, install it from:' + #13#10 + VCRedistUrl,
                       mbInformation, MB_OK, IDOK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and VCRuntimeMissing then
    InstallVCRuntime;
end;
