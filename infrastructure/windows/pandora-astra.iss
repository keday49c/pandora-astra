; Pandora Astra - instalador Inno Setup (por usuário, sem administrador).
; Gerado por build-installer.ps1, que passa /DAppVersion e /DSourceDir.
; Dados do usuário ficam em %LOCALAPPDATA%\PandoraAstra\data e NÃO são
; apagados na desinstalação.
#ifndef AppVersion
  #define AppVersion "0.6.3"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\windows\app\PandoraAstra"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist\windows"
#endif

[Setup]
AppId={{8F3A2C41-6B7D-4E19-9A52-1A2B3C4D5E01}
AppName=Pandora Astra
AppVersion={#AppVersion}
AppPublisher=Lamayo Automações
DefaultDirName={localappdata}\Programs\PandoraAstra
DefaultGroupName=Pandora Astra
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=PandoraAstra-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=Pandora Astra {#AppVersion}
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Pandora Astra"; Filename: "{app}\PandoraAstra.exe"
Name: "{autodesktop}\Pandora Astra"; Filename: "{app}\PandoraAstra.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PandoraAstra.exe"; Description: "Abrir o Pandora Astra agora"; Flags: nowait postinstall skipifsilent
