[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputDirectory)

$ErrorActionPreference = 'Stop'
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    throw 'Run this script from an x64 Visual Studio Developer PowerShell with the Windows SDK.'
}

$output = (New-Item -Path $OutputDirectory -ItemType Directory -Force).FullName
Push-Location -LiteralPath $output
try {
    & cl.exe /nologo /std:c++20 /W4 /WX /EHsc /O2 /MT /DUNICODE /D_UNICODE /LD `
        (Join-Path $PSScriptRoot 'service.cpp') (Join-Path $PSScriptRoot 'registration.cpp') `
        /link User32.lib Ole32.lib Uuid.lib Advapi32.lib Shell32.lib `
        "/DEF:$(Join-Path $PSScriptRoot 'service.def')" /OUT:dictate-tsf.dll
    if ($LASTEXITCODE -ne 0) { throw "Windows text service build failed ($LASTEXITCODE)." }
    Get-Item -LiteralPath (Join-Path $output 'dictate-tsf.dll')
} finally {
    Pop-Location
}
