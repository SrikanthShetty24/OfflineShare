; Inno Setup script for Offline Share. UNTESTED (needs Windows + Inno Setup 6, free: https://jrsoftware.org/isinfo.php)
; Build:  build_windows.bat  (makes dist\OfflineShare.exe, then, if Inno Setup is installed, installer\OfflineShare-Setup.exe)
#define AppName "Offline Share"
#define AppVer "1.1"
[Setup]
AppId={{6B1B7C0E-5F7A-4C1D-9E55-0FF11E5A4E01}
AppName={#AppName}
AppVersion={#AppVer}
DefaultDirName={autopf}\OfflineShare
DefaultGroupName={#AppName}
OutputDir=installer
OutputBaseFilename=OfflineShare-Setup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
UninstallDisplayIcon={app}\OfflineShare.exe
; If SIGNTOOL is set by build_windows.bat the installer is signed too:
#ifdef SIGN
SignTool=mysign
#endif
[Files]
Source: "dist\OfflineShare.exe"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\OfflineShare.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\OfflineShare.exe"; Tasks: desktopicon
[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"
[Run]
; Firewall: allow the page (TCP 8765-8784) and device discovery (UDP 53318, mDNS 5353) on Private AND Public networks,
; because a hotspot made by this laptop is usually classed as Public.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Offline Share (page)"" dir=in action=allow protocol=TCP localport=8765-8784 profile=private,public program=""{app}\OfflineShare.exe"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Offline Share (discovery)"" dir=in action=allow protocol=UDP localport=53318,5353 profile=private,public program=""{app}\OfflineShare.exe"""; Flags: runhidden
Filename: "{app}\OfflineShare.exe"; Description: "Start Offline Share now"; Flags: postinstall nowait skipifsilent
[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Offline Share (page)"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Offline Share (discovery)"""; Flags: runhidden
