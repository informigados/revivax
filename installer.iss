#define AppName "RevivaX"
#define AppVersion "2.2.0"
#define AppPublisher "INformigados"
#define AppURL "https://github.com/informigados/revivax"
#define AppExeName "RevivaX.exe"
#define AppUserModelID "INformigados.RevivaX"
#ifndef DistDir
  #define DistDir "dist\RevivaX"
#endif

[Setup]
AppId={{B7D5A90A-2E2C-4E0F-8C53-3D43A4C2B5E7}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL=https://informigados.com.br/
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\{#AppExeName}
SetupIconFile=web\static\images\revivax.ico
VersionInfoVersion={#AppVersion}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
OutputDir=dist\installer
OutputBaseFilename=RevivaX-Setup
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
DisableProgramGroupPage=yes
ChangesAssociations=no
CloseApplications=yes
CloseApplicationsFilter=RevivaX.exe

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "portuguese"; MessagesFile: "compiler:Languages\Portuguese.isl"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[CustomMessages]
english.WebViewRequired=Install Microsoft Edge WebView2 Runtime to open RevivaX. Download it from https://developer.microsoft.com/microsoft-edge/webview2/
brazilianportuguese.WebViewRequired=Instale o Microsoft Edge WebView2 Runtime para abrir o RevivaX. Baixe em https://developer.microsoft.com/microsoft-edge/webview2/
portuguese.WebViewRequired=Instale o Microsoft Edge WebView2 Runtime para abrir o RevivaX. Transfira-o em https://developer.microsoft.com/microsoft-edge/webview2/
spanish.WebViewRequired=Instala Microsoft Edge WebView2 Runtime para abrir RevivaX. Descárgalo en https://developer.microsoft.com/microsoft-edge/webview2/

[Code]
function HasWebViewRuntime(RootKey: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(RootKey,
    'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version);
  Result := Result and (Version <> '') and (Version <> '0.0.0.0');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not (HasWebViewRuntime(HKLM32) or HasWebViewRuntime(HKCU)) then
    Result := CustomMessage('WebViewRequired');
end;
