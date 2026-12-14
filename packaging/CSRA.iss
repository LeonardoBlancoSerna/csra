#define AppVersion "0.1.0"

[Setup]
AppId={{D0DF7A11-9E12-4E34-9DF8-4A3B84DAB1C2}
AppName=CSRA
AppVersion={#AppVersion}
AppPublisher=CSRA Project
DefaultDirName={localappdata}\Programs\CSRA
DefaultGroupName=CSRA
UninstallDisplayIcon={app}\CSRA.exe
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
LicenseFile=..\TGSpeechBox\espeak-phonemizer\LICENSE-GPL3.txt
InfoBeforeFile=..\packaging\DISTRIBUTION-LICENSE.txt
OutputDir=..\dist
OutputBaseFilename=CSRA-Setup-{#AppVersion}-GPL-3.0-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
ChangesEnvironment=yes

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"; Flags: unchecked

[Files]
Source: "..\build\csra-dist\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\packaging\DISTRIBUTION-LICENSE.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\packaging\assets\csra-install.wav"; Flags: dontcopy

[Icons]
Name: "{group}\CSRA"; Filename: "{app}\CSRA.exe"; WorkingDir: "{app}"
Name: "{group}\Configuración de CSRA"; Filename: "{app}\CSRA.exe"; Parameters: "--settings"; WorkingDir: "{app}"
Name: "{group}\CSRA Plugin"; Filename: "{app}\csra-plugin.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\CSRA"; Filename: "{app}\CSRA.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\CSRA.exe"; Description: "Iniciar CSRA"; Flags: postinstall nowait skipifsilent

[Code]
function PlaySoundW(pszSound: string; hmod: Integer; fdwSound: LongWord): Boolean;
  external 'PlaySoundW@winmm.dll stdcall';

function ContainsPathEntry(PathValue, PathEntry: string): Boolean;
var
  Remaining, Entry: string;
  Separator: Integer;
begin
  Result := False;
  Remaining := PathValue + ';';
  while Remaining <> '' do
  begin
    Separator := Pos(';', Remaining);
    Entry := Trim(Copy(Remaining, 1, Separator - 1));
    Remaining := Copy(Remaining, Separator + 1, Length(Remaining));
    if CompareText(Entry, PathEntry) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function AddAppToUserPath: Boolean;
var
  ExistingPath, AppPath, NewPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', ExistingPath) then
    ExistingPath := '';
  AppPath := ExpandConstant('{app}');
  if ContainsPathEntry(ExistingPath, AppPath) then
  begin
    Result := True;
    Exit;
  end;
  if ExistingPath = '' then
    NewPath := AppPath
  else
    NewPath := ExistingPath + ';' + AppPath;
  Result := RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath);
end;

function RemoveAppFromUserPath(PathValue, AppPath: string): string;
var
  Remaining, Entry: string;
  Separator: Integer;
begin
  Result := '';
  Remaining := PathValue + ';';
  while Remaining <> '' do
  begin
    Separator := Pos(';', Remaining);
    Entry := Trim(Copy(Remaining, 1, Separator - 1));
    Remaining := Copy(Remaining, Separator + 1, Length(Remaining));
    if (Entry <> '') and (CompareText(Entry, AppPath) <> 0) then
    begin
      if Result <> '' then
        Result := Result + ';';
      Result := Result + Entry;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if not AddAppToUserPath() then
      MsgBox(
        'No se pudo agregar CSRA al PATH del usuario. Puede ejecutar csra-plugin.exe desde la carpeta de instalación.',
        mbInformation,
        MB_OK
      );
    if not WizardSilent() then
    begin
      ExtractTemporaryFile('csra-install.wav');
      PlaySoundW(ExpandConstant('{tmp}\csra-install.wav'), 0, $00020000);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExistingPath, UpdatedPath, AppPath: string;
begin
  if CurUninstallStep = usUninstall then
  begin
    if RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', ExistingPath) then
    begin
      AppPath := ExpandConstant('{app}');
      UpdatedPath := RemoveAppFromUserPath(ExistingPath, AppPath);
      if UpdatedPath = '' then
        RegDeleteValue(HKEY_CURRENT_USER, 'Environment', 'Path')
      else if UpdatedPath <> ExistingPath then
        RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', UpdatedPath);
    end;
  end;
end;
