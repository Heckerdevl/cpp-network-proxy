param([ValidateRange(1024,65535)][int]$DemoPort)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $options = @('config/server.conf')
    if ($DemoPort) { $options += @('--demo-port', $DemoPort) }
    & .\build-windows\proxy.exe @options
    if ($LASTEXITCODE) { throw "Proxy exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
