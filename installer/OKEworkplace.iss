; OKEworkplace 安装包（Inno Setup 6）
;
; LEGACY：2.5.3 及更早的 pywebview 壳安装脚本，保留用于回滚。
; Electron 正式包请使用 desktop/package.json 的 electron-builder 配置。
;
; 约定：
; - 按用户安装到 %LOCALAPPDATA%\Programs\OKEworkplace，无需管理员权限；
; - 只安装程序文件（exe + _internal + 图标），不打包任何运行数据；
; - 运行数据与凭证统一在 %LOCALAPPDATA%\OKEworkplace 下，升级/重装/卸载默认都不动；
; - 卸载时单独询问是否删除运行数据与授权凭证，默认保留。

#ifndef MyAppVersion
  #define MyAppVersion "2.5.3"
#endif

#define MyAppName "OKEworkplace"
#define MyAppPublisher "OKEworkplace"
#define MyAppExeName "OKEworkplace_v" + MyAppVersion + ".exe"
#define PayloadDir "..\dist\current"
#define IconFile "..\程序图标.ico"

[Setup]
AppId={{6F3A2C1E-9B74-4E0B-9C3D-5A1E7F2B8D64}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename={#MyAppName}_Setup_{#MyAppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\程序图标.ico
UninstallDisplayName={#MyAppName} {#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
AllowNoIcons=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加图标："; Flags: checkedonce

[Files]
; 只装当前版本程序文件；signals.db / user_trades.db / live_account.db / watchlist.json /
; logs / backups / .env 一律不打包、不覆盖。
Source: "{#PayloadDir}\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#IconFile}"; DestDir: "{app}"; DestName: "程序图标.ico"; Flags: ignoreversion

[InstallDelete]
; 升级时清掉旧版 exe 与旧 _internal，避免残留文件混用；不触碰用户数据与 .env
Type: files; Name: "{app}\OKEworkplace_v*.exe"
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\程序图标.ico"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\程序图标.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
; 首次引导标记由程序运行时写入；卸载时清掉，重装后才会再次出现一次
Type: files; Name: "{app}\.first_run_done"
; 旧版本曾把启动日志写在安装目录，这里顺手清理
Type: files; Name: "{app}\startup.log"
Type: files; Name: "{app}\startup_error.log"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataRoot: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  { 静默卸载保持数据，便于脚本化升级/排障时不误删 }
  if UninstallSilent then
    Exit;

  DataRoot := ExpandConstant('{localappdata}\OKEworkplace');
  if not DirExists(DataRoot) then
    Exit;

  if MsgBox('是否同时删除本机运行数据与授权凭证？' + #13#10 + #13#10 +
            DataRoot + #13#10 + #13#10 +
            '选择「否」将保留数据，重新安装后可直接继续使用（推荐）。',
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    DelTree(DataRoot, True, True, True);
  end;
end;
