# DAEX's first install on Windows, from a clone:  .\install.ps1  (any `daex update` flags pass
# through, e.g. .\install.ps1 --no-build). It installs nothing outside your user profile: what
# it cannot install itself (python, websockets, bun) it names, with the command, and stops.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$missing = $false

function Need($what, $hint) {
    Write-Host "x $what"
    Write-Host "    $hint"
    $script:missing = $true
}

Write-Host "DAEX: installing from $here"

# python 3.10+, with websockets (skip Microsoft Store app-execution stubs that fail to run)
$python = $null
$pythonVersion = $null
foreach ($candidate in @("python", "python3")) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    try {
        $ver = & $cmd.Source -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver) {
            $python = $cmd.Source
            $pythonVersion = $ver.Trim()
            break
        }
    } catch {}
}

if (-not $python) {
    Need "python is not installed" "winget install Python.Python.3.12   (or https://www.python.org/downloads/)"
} else {
    & $python -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Need "python is $pythonVersion; DAEX needs 3.10 or newer" "winget install Python.Python.3.12"
    } else {
        & $python -c "import websockets" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Need "python has no websockets (the Portal needs it)" "$python -m pip install --user websockets"
        }
    }
}

# bun, for the TUI: its installer is a script from the web, so you run it, not this
$bunPath = Get-Command bun -ErrorAction SilentlyContinue
$bunLocal = Join-Path $HOME ".bun\bin\bun.exe"
if (-not $bunPath -and -not (Test-Path $bunLocal)) {
    Need "bun is not installed (the TUI runs on it)" 'powershell -c "irm bun.sh/install.ps1 | iex"   (see https://bun.sh)'
}

if ($missing) {
    Write-Host ""
    Write-Host "Install what is missing above, then run .\install.ps1 again."
    exit 1
}

# `daex` on the PATH: a wrapper in ~\.local\bin pointing at this checkout
& $python (Join-Path $here "daexcli.py") install
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$bindir = Join-Path $HOME ".local\bin"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$entries = @($userPath -split ";" | Where-Object { $_ -and $_.Trim() -ne "" })
if (-not ($entries | Where-Object { $_.TrimEnd("\") -ieq $bindir.TrimEnd("\") })) {
    $newPath = if ($entries.Count) { ($entries + $bindir) -join ";" } else { $bindir }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Host "  added $bindir to your user PATH"
}
if (-not (($env:Path -split ";") | Where-Object { $_.TrimEnd("\") -ieq $bindir.TrimEnd("\") })) {
    $env:Path = "$bindir;$env:Path"
}

# the rest: packages, checks, build, the Portal
& $python (Join-Path $here "daexcli.py") update @args
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
$wrapper = Join-Path $bindir "daex.cmd"
$found = Get-Command daex -ErrorAction SilentlyContinue
if ($found -and $found.Source -ieq $wrapper) {
    Write-Host "Done. Run: daex"
} else {
    Write-Host "Done. Open a new shell, then run: daex"
    Write-Host "Until then: $wrapper"
}
Write-Host "To hand work to Claude Code, Codex and the like: daex agent list (or pick one in setup)"
