#ifndef AppVersion
  #define AppVersion "0.9.0"
#endif
[Setup]
AppId={{A53FC1B8-467E-4A22-92C7-48C876B02467}
AppName=Mobile Service Hub
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\MobileServiceHub
DefaultGroupName=Mobile Service Hub
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
OutputDir=..\..\dist\installer
OutputBaseFilename=MobileServiceHub-{#AppVersion}-x64
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\MobileServiceHub.exe
[Files]
Source: "..\..\dist\windows\MobileServiceHub\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\Mobile Service Hub"; Filename: "{app}\MobileServiceHub.exe"; WorkingDir: "{app}"
[Run]
Filename: "{app}\MobileServiceHub.exe"; Description: "Launch Mobile Service Hub"; Flags: nowait postinstall skipifsilent unchecked
