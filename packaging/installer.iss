; Inno Setup script for the Dafeiyu launcher. Built by .github/workflows/build.yml:
;   ISCC /DAppVersion=0.1.0 packaging\installer.iss   (expects dist\Dafeiyu from PyInstaller)
; Installs for the current user only (no admin rights). Her data lives in %APPDATA%\Dafeiyu and is
; never touched by installing, updating or uninstalling.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{A1329982-2D71-4B67-8F5F-154B7A9D3A6C}
AppName=大肥鱼 Dafeiyu
AppVersion={#AppVersion}
AppVerName=大肥鱼 Dafeiyu {#AppVersion}
AppPublisher=zetzilin
AppPublisherURL=https://github.com/zetzilin/dafeiyu-app
AppSupportURL=https://github.com/zetzilin/dafeiyu-app/issues
AppUpdatesURL=https://github.com/zetzilin/dafeiyu-app/releases
DefaultDirName={autopf}\Dafeiyu
DefaultGroupName=大肥鱼
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Dafeiyu-Setup-{#AppVersion}
UninstallDisplayIcon={app}\Dafeiyu.exe
SetupIconFile=icon.ico
; Tell Explorer to refresh icons, so an update shows the new icon instead of a cached old one.
ChangesAssociations=yes
UninstallDisplayName=大肥鱼 Dafeiyu
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no

[Languages]
Name: "chs"; MessagesFile: "ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\Dafeiyu\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\大肥鱼"; Filename: "{app}\Dafeiyu.exe"
Name: "{group}\{cm:UninstallProgram,大肥鱼}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\大肥鱼"; Filename: "{app}\Dafeiyu.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Dafeiyu.exe"; Description: "{cm:LaunchProgram,大肥鱼}"; Flags: nowait postinstall skipifsilent
; Updating from inside the app runs this installer silently: open the new version when done.
Filename: "{app}\Dafeiyu.exe"; Flags: nowait; Check: WizardSilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /IM Dafeiyu.exe /F"; Flags: runhidden; RunOnceId: "StopDafeiyu"
