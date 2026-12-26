$ErrorActionPreference = 'Stop'
$tools = Join-Path (Split-Path -Parent $PSScriptRoot) '.work\tools'
New-Item -ItemType Directory -Force $tools | Out-Null

function Install-PortableArchive($release, $sha256, $installed) {
    $file = Join-Path $tools (Split-Path $release -Leaf)
    if (!(Test-Path -LiteralPath $file)) {
        & curl.exe -qfsSL --retry 2 --proto '=https' "https://github.com/$release" -o $file
        if ($LASTEXITCODE) { throw "Download failed for $release" }
    }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $sha256) {
        throw "SHA-256 mismatch. Check the cached archive at $file"
    }
    Write-Host "Verified $file"
    if (!(Test-Path -LiteralPath (Join-Path $tools $installed))) {
        & tar.exe -xkf $file -C $tools
        if ($LASTEXITCODE) { throw "Extraction failed for $file" }
    }
}

# SHA-256 digests from the publishers' GitHub release asset metadata.
Install-PortableArchive 'ninja-build/ninja/releases/download/v1.13.2/ninja-win.zip' `
    '07fc8261b42b20e71d1720b39068c2e14ffcee6396b76fb7a795fb460b78dc65' 'ninja.exe'
Install-PortableArchive 'Kitware/CMake/releases/download/v4.5.2/cmake-4.5.2-windows-x86_64.zip' `
    '146cb18047db605762c0ac1297fc52236d6d03ac0b866a40bbd680534d96d01d' 'cmake-4.5.2-windows-x86_64'
Install-PortableArchive 'mstorsjo/llvm-mingw/releases/download/20261215/llvm-mingw-20261215-ucrt-x86_64.zip' `
    '3a8a99a53ba23f48e8f9c41214e3170a97aeb1b0b7d9dd2eb4e2c514669a2797' 'llvm-mingw-20261215-ucrt-x86_64'
