; 采纳阿茶安装器草稿。卸载只删程序目录，不删 %APPDATA%\Hearth。
; 还没编译。要先有 dist\Hearth\。

[Setup]
AppName=Hearth 家庭聊天室
AppVersion=0.2.0
DefaultDirName={autopf}\Hearth
DefaultGroupName=Hearth
UninstallDisplayIcon={app}\Hearth.exe
OutputBaseFilename=HearthSetup
Compression=lzma2
PrivilegesRequired=lowest
; 应用开着时再装一次，默认会被正在占用的 exe 挡成 exit=5（实测）。
; Restart Manager 会先请程序退出，装完再拉起来，升级不再静默失败。
CloseApplications=yes
RestartApplications=no
; 知道程序自己的互斥体名，Inno 才能靠 Restart Manager 找到并请它退出；
; 只写 CloseApplications 时它找不到目标，实测仍是 exit=5。
AppMutex=Local\Hearth.Desktop.SingleInstance

[Files]
Source: "dist\Hearth\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{group}\Hearth"; Filename: "{app}\Hearth.exe"; IconFilename: "{app}\_internal\hearth\web\hearth.ico"
Name: "{autodesktop}\Hearth"; Filename: "{app}\Hearth.exe"; IconFilename: "{app}\_internal\hearth\web\hearth.ico"
Name: "{group}\卸载 Hearth"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\Hearth.exe"; Description: "立即运行"; Flags: nowait postinstall skipifsilent
