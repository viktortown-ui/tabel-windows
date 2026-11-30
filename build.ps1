param(
    [switch]$Portable,
    [switch]$Installer,
    [string]$NsisPath = 'makensis.exe',
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'dist')
)

$ErrorActionPreference = 'Stop'
if ($Portable -and $Installer) {
    throw 'Use either -Portable or -Installer.'
}
$output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
$build = Join-Path $PSScriptRoot 'build'
$compiler = if ($Installer) { (Get-Command $NsisPath -CommandType Application).Source }

Push-Location -LiteralPath $PSScriptRoot
try {
    $icon = (Resolve-Path -LiteralPath 'icon.ico').Path
    $profile = if ($Portable) {
        @('--onefile', '--name', 'TabelPortable', (Join-Path $PSScriptRoot 'portable.py'))
    } else {
        @('--onedir', '--name', 'Tabel', (Join-Path $PSScriptRoot 'app.py'))
    }
    python -m PyInstaller --noconfirm --windowed --icon $icon --add-data "$icon;." --exclude-module numpy `
        --distpath $output --workpath $build --specpath $build @profile
    if ($LASTEXITCODE -ne 0) {
        throw 'PyInstaller could not build Tabel.'
    }
    if ($Installer) {
        $app = Join-Path $output 'Tabel'
        python build_notices.py $app (Split-Path -Parent $compiler)
        if ($LASTEXITCODE -ne 0) {
            throw 'Could not collect third-party license notices.'
        }
        $setup = Join-Path $output 'TabelSetup.exe'
        & $compiler /INPUTCHARSET UTF8 /V2 /WX "/DAPP_DIR=$app" "/DOUT_FILE=$setup" setup.nsi
        if ($LASTEXITCODE -ne 0) {
            throw 'NSIS could not build TabelSetup.exe.'
        }
    }
} finally {
    Pop-Location
}
