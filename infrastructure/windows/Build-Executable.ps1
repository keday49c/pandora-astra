# Pandora Astra — build manual/prova de executável na VM Windows.
# O build de produção roda dentro do app (job assíncrono, cota por plano);
# este script chama o MESMO código (app.services.executable) para prova
# operacional e diagnóstico de toolchain.
#
# Uso:
#   .\Build-Executable.ps1 -Status
#   .\Build-Executable.ps1 -Platform windows -ProjectDir F:\tmp\meu-app `
#       -AppName "Meu App" -OutDir F:\tmp\saida
#   .\Build-Executable.ps1 -Platform android -ProjectDir F:\tmp\meu-app `
#       -AppName "Meu App" -OutDir F:\tmp\saida
#
# Pré-requisitos (verificados em 2026-12-23):
#   Windows: PyInstaller no Python do sistema (C:\Python312, 6.22.3) +
#            Microsoft Edge/WebView2 (janela própria do app gerado).
#   Android: JDK 17 + Android SDK em F:\PandoraAstra\toolchain\
#            (jdk-17*, android-sdk com platform android-34 e
#            build-tools) ou JAVA_HOME/ANDROID_SDK_ROOT definidos.
param(
    [switch]$Status,
    [ValidateSet("windows", "android")]
    [string]$Platform = "windows",
    [string]$ProjectDir,
    [string]$AppName,
    [string]$OutDir,
    [string]$Root = "F:\PandoraAstra",
    [string]$BuildPython = "C:\Python312\python.exe"
)
$ErrorActionPreference = "Stop"
$Repo = Join-Path $Root "repo"
if (-not (Test-Path $BuildPython)) { $BuildPython = "python" }

Push-Location $Repo
try {
    if ($Status) {
        & $BuildPython -m app.services.executable status
        exit $LASTEXITCODE
    }
    if (-not $ProjectDir -or -not $AppName -or -not $OutDir) {
        throw "Informe -ProjectDir, -AppName e -OutDir (ou use -Status)."
    }
    $StorageDir = Join-Path $Root "data\storage"
    & $BuildPython -m app.services.executable "build-$Platform" `
        --project-dir $ProjectDir --name $AppName --out $OutDir `
        --storage-dir $StorageDir
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
