$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
& python.exe "$root\tests\test.py" "$root\build-windows\proxy.exe"
if ($LASTEXITCODE) { throw 'Integration tests failed' }
& python.exe "$root\tests\overload.py" "$root\build-windows\proxy.exe"
if ($LASTEXITCODE) { throw 'Overload tests failed' }
& python.exe "$root\tests\cache_test.py" "$root\build-windows\proxy.exe"
if ($LASTEXITCODE) { throw 'Cache tests failed' }
