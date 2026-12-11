; 本末 M6 定制电机 485 上位机 —— Inno Setup 安装包脚本（无 ISPP，纯 [Setup] 指令）
; 编译：ISCC.exe 安装包.iss

[Setup]
AppId={{A6E1B3C4-9F27-4C58-9B1F-2D7A5E0C8F31}
AppName=本末 M6 定制电机 485 上位机
AppVersion=1.3.0
AppVerName=本末 M6 定制电机 485 上位机 v1.3.0
AppPublisher=本末
AllowNetworkDrive=no
DefaultDirName={autopf}\本末M6_485上位机
DefaultGroupName=本末 M6 485 上位机
DisableProgramGroupPage=yes
PrivilegesRequired=admin
OutputDir=..\..\02_上位机\发布\安装包
OutputBaseFilename=本末M6_485上位机_安装程序_v1.3.0
SetupIconFile=..\..\02_上位机\m6.ico
UninstallDisplayIcon={app}\本末M6_485上位机.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes

[Languages]
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
Source: "..\..\02_上位机\发布\本末M6_485上位机\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\本末 M6 485 上位机\本末 M6 定制电机 485 上位机"; Filename: "{app}\本末M6_485上位机.exe"; WorkingDir: "{app}"
Name: "{autoprograms}\本末 M6 485 上位机\卸载 本末 M6 485 上位机"; Filename: "{uninstallexe}"
Name: "{autodesktop}\本末 M6 485 上位机"; Filename: "{app}\本末M6_485上位机.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\本末M6_485上位机.exe"; Description: "立即运行 本末 M6 485 上位机"; Flags: nowait postinstall skipifsilent