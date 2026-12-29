param(
    [switch]$SearchOnly,
    [switch]$GitOnly,
    [switch]$TransferOnly,
    [switch]$RmOnly,
    [string]$GrepExe,
    [string]$RgExe
)

$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if (@($SearchOnly, $GitOnly, $TransferOnly, $RmOnly).Where({ $_.IsPresent }).Count -gt 1) {
        throw 'Choose only one of -SearchOnly, -GitOnly, -TransferOnly and -RmOnly'
    }
    New-Item -ItemType Directory -Force -Path bin | Out-Null
    if (-not $SearchOnly) {
        $tools = if ($GitOnly) { 'gitmeta' } elseif ($TransferOnly) { 'transfer' } elseif ($RmOnly) {
            'rm'
        } else {
            'du','walk','gitmeta','transfer','rm'
        }
        foreach ($tool in $tools) {
            $libraries = @()
            if ($tool -eq 'transfer') { $libraries += '-lntdll','-lbcrypt' }
            if ($tool -eq 'rm') { $libraries += '-lntdll' }
            & g++.exe -std=c++20 -O3 -Wall -Wextra -Wpedantic -municode -static -s "src/$tool.cpp" -o "bin/wsl-turbo-$tool.exe" @libraries
            if ($LASTEXITCODE -ne 0) { throw "Failed to build wsl-turbo-$tool.exe" }
        }
    }
    if ($GitOnly -or $TransferOnly -or $RmOnly) { return }

    # Git's GNU grep needs the MSYS DLLs next to it. Resolve it once at build
    # time. Never look for Windows executables inside the directory being searched.
    if (-not $GrepExe) {
        $git = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($git) {
            $gitRoot = Split-Path -Parent (Split-Path -Parent $git.Source)
            $candidate = Join-Path $gitRoot 'usr\bin\grep.exe'
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $GrepExe = $candidate }
        }
    }
    if ($GrepExe) {
        $grep = Get-Item -LiteralPath $GrepExe
        if ($grep.Name -ne 'grep.exe' -or $grep.PSIsContainer -or $grep.FullName -notmatch '^[a-z]:\\') {
            throw 'Expected the local path to GNU grep.exe'
        }
        [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'bin\grep.path'), $grep.FullName)
        Write-Host "Using GNU grep from $($grep.FullName)"
    } else {
        Write-Warning 'GNU grep.exe not found. Keeping the current setup or using Linux grep.'
    }

    # A standalone local copy keeps working across Windows app updates and in
    # terminals with a different PATH. bin/ is private to this installation.
    if (-not $RgExe) {
        $rg = Get-Command rg.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($rg) { $RgExe = $rg.Source }
    }
    if ($RgExe) {
        $rg = Get-Item -LiteralPath $RgExe
        if ($rg.Name -ne 'rg.exe' -or $rg.PSIsContainer -or $rg.FullName -notmatch '^[a-z]:\\') {
            throw 'Expected the local path to ripgrep rg.exe'
        }
        Copy-Item -LiteralPath $rg.FullName -Destination 'bin\wsl-turbo-rg.exe' -Force
        Write-Host "Using a local copy of $($rg.FullName)"
    } elseif (-not (Test-Path -LiteralPath 'bin\wsl-turbo-rg.exe' -PathType Leaf)) {
        Write-Warning 'rg.exe not found. Using Linux rg.'
    }
} finally {
    Pop-Location
}
