; DeltaForceMaa Windows Inno Setup 6 安装包脚本
; 前置条件：先运行 python tools\build_release.py --version 1.0.0 生成便携目录
; 然后在 Inno Setup Compiler 中打开此脚本并按 Ctrl+F9 编译，即可生成 DeltaForceMaa-Setup-v1.0.0-win64.exe

#define AppName "DeltaForceMaa"
#define AppVersion "1.0.0"
#define AppPublisher "DeltaForceMaa"
#define AppExeName "DeltaForceMaa.exe"
#define SourceDir "..\..\release\DeltaForceMaa-v1.0.0-win64-portable"

[Setup]
AppId={{8D6B4F30-2A93-4E9C-A7E8-6B514F8C2A10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\release
OutputBaseFilename=DeltaForceMaa-Setup-v{#AppVersion}-win64
SetupIconFile=..\..\resource\icon\deltaforce_maa.ico
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; 保留用户已修改的 user_config.yaml（仅在不存在时写入默认模板）
Source: "{#SourceDir}\user_config.yaml"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "user_config.yaml,cloud-shell\cache\*,debug\*,captures\*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
function IsWebView2Installed(): Boolean;
var
  Ver: String;
begin
  Result :=
    RegQueryStringValue(HKLM64, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) or
    RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) or
    RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver);
  if Result and (Ver = '') then
    Result := False;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ErrorCode: Integer;
begin
  if (CurStep = ssPostInstall) and (not IsWebView2Installed()) then
  begin
    if MsgBox('检测到当前系统尚未安装 Microsoft Edge WebView2 运行时（云游戏套壳浏览器依赖该组件）。' + #13#10 +
              '是否立即打开微软官方页面下载 Evergreen 安装程序？', mbConfirmation, MB_YESNO) = IDYES then
    begin
      ShellExec('open', 'https://go.microsoft.com/fwlink/p/?LinkId=2124703', '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
    end;
  end;
end;
