param([switch]$Verify)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        throw 'Create .venv and install requirements.txt and requirements-build.txt first.'
    }
    & $python -m unittest
    if ($LASTEXITCODE -ne 0) { throw 'Unit tests failed.' }
    & $python -m PyInstaller --noconfirm --onefile --windowed --name FundManager --specpath build main.py
    if ($LASTEXITCODE -ne 0) { throw 'Packaging failed.' }

    $package = Join-Path $PSScriptRoot 'dist\FundManager.exe'
    if ($Verify) {
        $previousPlatform = $env:QT_QPA_PLATFORM
        try {
            $env:QT_QPA_PLATFORM = 'offscreen'
            $process = Start-Process -FilePath $package -ArgumentList '--smoke-test' -WindowStyle Hidden -Wait -PassThru
            if ($process.ExitCode -ne 0) { throw "Packaged app smoke test failed ($($process.ExitCode))." }
        } finally {
            $env:QT_QPA_PLATFORM = $previousPlatform
        }
    }
    Write-Output $package
} finally {
    Pop-Location
}
