#ifndef BundleDir
  #error BundleDir is required
#endif
#ifndef ReleaseDir
  #error ReleaseDir is required
#endif
#ifndef NativeVersion
  #error NativeVersion is required
#endif

[Setup]
AppId={{6BBA1D3A-FEC4-4B4B-A023-790D1F897920}
AppName=Hearth
AppVersion={#NativeVersion}
DefaultDirName={localappdata}\Programs\Hearth Native
DefaultGroupName=Hearth
UninstallDisplayIcon={app}\HearthNative.exe
OutputDir={#ReleaseDir}
OutputBaseFilename=HearthSetup-{#NativeVersion}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
CloseApplications=no
RestartApplications=no
WizardStyle=modern
SetupIconFile={#BundleDir}\_internal\hearth.ico

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RoomDist}\HearthRoom.exe"; DestDir: "{app}\room"; Flags: ignoreversion
Source: "{#NativeDir}\config.standalone.json"; DestDir: "{app}\room"; DestName: "config.json"; Flags: onlyifdoesntexist

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "autostart"; Description: "Start the client in the notification area on sign-in"; Flags: unchecked
Name: "roomservice"; Description: "Install the local room service (standalone room for a company PC; do NOT select on the home machine)"; Flags: unchecked

[Icons]
Name: "{group}\Hearth"; Filename: "{app}\HearthNative.exe"
Name: "{autodesktop}\Hearth"; Filename: "{app}\HearthNative.exe"; Tasks: desktopicon
Name: "{userstartup}\Hearth"; Filename: "{app}\HearthNative.exe"; Parameters: "--tray"; Tasks: autostart
Name: "{userstartup}\HearthRoom"; Filename: "{app}\room\HearthRoom.exe"; Parameters: "--config ""{app}\room\config.json"" serve"; Tasks: roomservice

[InstallDelete]
Type: files; Name: "{userprograms}\Hearth Native\Hearth Native.lnk"
Type: dirifempty; Name: "{userprograms}\Hearth Native"
Type: files; Name: "{autodesktop}\Hearth Native.lnk"
Type: files; Name: "{userstartup}\Hearth Native.lnk"
Type: files; Name: "{userstartup}\HearthRoom.lnk"; Tasks: not roomservice
Type: files; Name: "{userstartup}\Hearth.lnk"; Tasks: not autostart
Type: files; Name: "{autodesktop}\Hearth.lnk"; Tasks: not desktopicon

[Run]
Filename: "{app}\room\HearthRoom.exe"; Parameters: "--config ""{app}\room\config.json"" serve"; Flags: nowait postinstall skipifsilent; Tasks: roomservice
Filename: "{app}\HearthNative.exe"; Description: "Open Hearth"; Flags: nowait postinstall skipifsilent
