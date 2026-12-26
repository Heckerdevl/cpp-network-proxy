$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$tools = Join-Path $root '.work\tools'
$llvm = Join-Path $tools 'llvm-mingw-20261215-ucrt-x86_64\bin'
$cmake = Join-Path $tools 'cmake-4.5.2-windows-x86_64\bin\cmake.exe'
$build = Join-Path $root 'build-windows'
$previousPath = $env:Path
try {
    $env:Path = "$llvm;$tools;$previousPath"
    # Keep the executable usable outside this session, including in test subprocesses.
    & $cmake -S $root -B $build -G Ninja -DCMAKE_BUILD_TYPE=Release `
        "-DCMAKE_MAKE_PROGRAM=$tools\ninja.exe" "-DCMAKE_CXX_COMPILER=$llvm\clang++.exe" `
        '-DCMAKE_EXE_LINKER_FLAGS=-static' '-DCMAKE_CXX_STANDARD=17'
    if ($LASTEXITCODE) { throw 'CMake configuration failed' }
    & $cmake --build $build --parallel 4
    if ($LASTEXITCODE) { throw 'Compilation failed' }
} finally {
    $env:Path = $previousPath
}
