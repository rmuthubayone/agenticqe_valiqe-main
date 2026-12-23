<#
.SYNOPSIS
BayOne VALIQE: sets up this code folder as a new installation on a Windows machine, with a PostgreSQL database.

.DESCRIPTION
Run it from a clone of the repository (the code folder), in Windows PowerShell or PowerShell 7:

    powershell -ExecutionPolicy Bypass -File deploy\setup.ps1 -CreateDatabase

Every folder is chosen by you; by default they sit beside the code folder:
    <parent>\<code folder>    the code (this clone), with its Python environment in .venv
    <parent>\VALIQE-home      the installation home: settings, the data folder, logs, backups (-HomeDir)
    <parent>\selfheal         the self-healing repository, required by the portal (-SelfHeal, -SelfHealGit)

The one script for every installation: only git is needed before it (to clone the code; a zip of it works too, and
then the set-up installs git). What it does, each step skipped when already done (it can be run again):
    1. the programs: Python 3.14, git, Node.js (LTS), Ollama and Claude Code, each installed with winget when it is
       missing; PostgreSQL too (-PostgresPackage) when the database is on this machine and -CreateDatabase is given;
       the self-healing folder (cloned from -SelfHealGit when missing) and the PostgreSQL client tools (psql,
       pg_dump; -PgBin, else found on the PATH or under Program Files\PostgreSQL)
    2. makes the Python environment and installs the locked packages (requirements-lock-hashes.txt), the extras of
       pyproject.toml it needs (postgres; -Robot: robot too, then rfbrowser init) and Chromium
    3. the database: with -CreateDatabase it makes the user and the database as the PostgreSQL superuser
       (-PgSuperUser); either way it signs in as the user and refuses a database that already holds tables
    4. makes the installation home on that database (the password goes to the home's private database.secrets.json)
    5. creates the first platform administrator (-AdminName), asking for the password
    6. pulls the local model and its embedding model with Ollama (names from the home's model_config.json), when the
       local model runs on this machine
    7. writes <home>\start-valiqe.ps1, which starts the portal with this installation's settings
       (-RegisterTask: a scheduled task runs it at sign-in, deploy\valiqe-task.ps1; needs an elevated PowerShell)
    8. starts the portal and waits until it answers (-NoStart: not started)

Run it in a PowerShell started as administrator: winget then installs without asking, else Windows asks to confirm
each program. -NoInstall installs no program and pulls no model: it only checks, and lists at the end what is missing
(a machine where software comes through an approved channel). Left for the person, and listed at the end: signing in
to Claude Code once with the Claude plan, and adding the project's frameworks.

Passwords are asked without showing them. For an unattended set-up give them in files instead (first line read; keep
them private and delete them afterwards): -DbPasswordFile, -PgSuperPasswordFile, -AdminPasswordFile. A password is
never put on a command line: the PostgreSQL installer gets the superuser's password in a temporary option file, removed
right after.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File deploy\setup.ps1 -CreateDatabase
A new machine with the database on it: installs what is missing (PostgreSQL included), makes the user and database
"valiqe" and the home beside the code.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File deploy\setup.ps1 -CreateDatabase -NoInstall
The same, installing nothing: stops at what the set-up cannot do without (Python, git, the PostgreSQL client tools)
and lists the other missing programs at the end.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File deploy\setup.ps1 -HomeDir "<ROOT>\VALIQE-home" -DatabaseUrl "postgresql://valiqe@dbserver:5432/valiqe?sslmode=require"
A database made for you on a server: only its user's password is asked.
#>
[CmdletBinding()]
param(
    [string]$HomeDir,
    [string]$SelfHeal,
    [string]$SelfHealGit,
    [string]$Python,
    [string]$DatabaseUrl = "postgresql://valiqe@127.0.0.1:5432/valiqe",
    [switch]$CreateDatabase,
    [string]$PgSuperUser = "postgres",
    [string]$PgBin,
    [string]$AdminName = "admin",
    [int]$Port = 8765,
    [switch]$Robot,
    [switch]$NoInstall,
    [string]$PostgresPackage = "PostgreSQL.PostgreSQL.18",
    [switch]$RegisterTask,
    [switch]$NoStart,
    [string]$DbPasswordFile,
    [string]$PgSuperPasswordFile,
    [string]$AdminPasswordFile
)

$ErrorActionPreference = "Stop"
$Code = Split-Path $PSScriptRoot -Parent
$Parent = Split-Path $Code -Parent
if (-not $HomeDir) { $HomeDir = Join-Path $Parent "VALIQE-home" }
if (-not $SelfHeal) { $SelfHeal = Join-Path $Parent "selfheal" }
$HomeDir = [IO.Path]::GetFullPath($HomeDir)
$SelfHeal = [IO.Path]::GetFullPath($SelfHeal)
$Venv = Join-Path $Code ".venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"
$Later = New-Object System.Collections.Generic.List[string]     # what is left for the person to do
$OutputEncoding = New-Object System.Text.UTF8Encoding $false     # text piped to psql and python: UTF-8

function Write-Step([string]$text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Write-Done([string]$text) { Write-Host "   $text" -ForegroundColor Green }
function Write-Note([string]$text) { Write-Host "   $text" -ForegroundColor Yellow }
function Stop-Setup([string]$text) { Write-Host ""; Write-Host "Set-up stopped: $text" -ForegroundColor Red; exit 1 }

# a program run with its arguments; a non-zero exit stops the set-up with what failed
function Invoke-Native([string]$exe, [string[]]$arguments, [string]$what) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { Stop-Setup "$what failed (exit code $LASTEXITCODE)" }
}

# a password: the file's first line, else asked without showing it (twice when it is a new one)
function Get-Secret([string]$file, [string]$prompt, [switch]$confirm) {
    if ($file) {
        if (-not (Test-Path -LiteralPath $file)) { Stop-Setup "the password file $file does not exist" }
        $value = (Get-Content -LiteralPath $file -TotalCount 1)
        if (-not $value) { Stop-Setup "the password file $file is empty" }
        return [string]$value
    }
    while ($true) {
        $one = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR((Read-Host -AsSecureString $prompt)))
        if (-not $one) { Write-Note "an empty password is not allowed"; continue }
        if (-not $confirm) { return $one }
        $two = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR((Read-Host -AsSecureString "Again")))
        if ($one -ceq $two) { return $one }
        Write-Note "the two passwords differ: again"
    }
}

# the PATH as Windows keeps it (machine, then user, then this window's own): a program winget has just installed is
# found without opening a new window
function Update-SessionPath {
    $parts = New-Object System.Collections.Generic.List[string]
    $all = @([Environment]::GetEnvironmentVariable("Path", "Machine"), [Environment]::GetEnvironmentVariable("Path", "User"), $env:Path) -join ";"
    foreach ($part in $all.Split(";")) { if ($part -and -not $parts.Contains($part)) { $parts.Add($part) } }
    $env:Path = $parts -join ";"
}

# a program from winget, by its exact package id; true when winget installed it. -NoInstall, or no winget on the
# machine: nothing is installed and false comes back (the caller says what is missing)
$Winget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
function Install-Program([string]$id, [string]$what, [string[]]$extra = @()) {
    if ($NoInstall) { return $false }
    if (-not $Winget) { Write-Note "winget is not on this machine: $what is not installed by this set-up"; return $false }
    Write-Note "installing $what (winget $id) ..."
    $wingetArgs = @("install", "--id", $id, "--exact", "--source", "winget", "--silent", "--disable-interactivity",
                    "--accept-package-agreements", "--accept-source-agreements") + $extra
    $ErrorActionPreference = "Continue"
    & winget @wingetArgs | Out-Host
    $code = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    Update-SessionPath
    if ($code -ne 0) { Write-Note "winget could not install $what (exit code $code)"; return $false }
    Write-Done "$what installed"
    return $true
}

# Python 3.14: -Python, else the py launcher, python on the PATH, or the folders its installer uses
function Find-Python {
    $ErrorActionPreference = "Continue"          # Windows PowerShell 5.1: a native program's stderr is not an error here
    foreach ($try in @(@("py", "-3.14"), @("python"))) {
        if (-not (Get-Command $try[0] -ErrorAction SilentlyContinue)) { continue }
        $found = & $try[0] @($try | Select-Object -Skip 1) -c "import sys; print(sys.executable if sys.version_info[:2] == (3, 14) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) {
            $exe = ([string]($found | Select-Object -Last 1)).Trim()
            if ($exe) { return $exe }
        }
    }
    foreach ($exe in @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"), (Join-Path $env:ProgramFiles "Python314\python.exe"))) {
        if (Test-Path -LiteralPath $exe) { return $exe }
    }
    return ""
}

# the folder of psql: on the PATH, else the newest under Program Files\PostgreSQL
function Find-PgBin {
    $cmd = Get-Command psql -ErrorAction SilentlyContinue
    if ($cmd) { return (Split-Path $cmd.Source -Parent) }
    $found = Get-ChildItem -Path "$env:ProgramFiles\PostgreSQL\*\bin\psql.exe" -ErrorAction SilentlyContinue |
        Sort-Object { [int]("0" + [regex]::Match((Split-Path (Split-Path (Split-Path $_.FullName -Parent) -Parent) -Leaf), '\d+').Value) } -Descending |
        Select-Object -First 1
    if ($found) { return (Split-Path $found.FullName -Parent) }
    return ""
}

# psql as `user` with `password` (through the environment only); the SQL comes on standard input
function Invoke-Psql([string]$user, [string]$password, [string]$database, [string]$sql) {
    $before = $env:PGPASSWORD
    $env:PGPASSWORD = $password; $env:PGCLIENTENCODING = "UTF8"
    try {
        $out = $sql | & $Psql -X -q -t -A -v ON_ERROR_STOP=1 -h $DbHost -p $DbPort -U $user -d $database
        return @{ ok = ($LASTEXITCODE -eq 0); out = (($out | Out-String).Trim()) }
    } finally { $env:PGPASSWORD = $before }
}

Write-Host "BayOne VALIQE set-up" -ForegroundColor Cyan
Write-Host "   code folder   $Code"
Write-Host "   home          $HomeDir"
Write-Host "   self-healing  $SelfHeal"
Write-Host "   database      $DatabaseUrl"

# the database address: postgresql://user@host:port/database[?schema=..&sslmode=..], never with a password
try { $Uri = [Uri]$DatabaseUrl } catch { Stop-Setup "-DatabaseUrl is not an address: $DatabaseUrl" }
if ($Uri.Scheme -notin @("postgresql", "postgres")) { Stop-Setup "-DatabaseUrl must start with postgresql://" }
if ($Uri.UserInfo -match ":") { Stop-Setup "do not put the password in -DatabaseUrl: it is asked (or read from -DbPasswordFile)" }
$DbUser = [Uri]::UnescapeDataString($Uri.UserInfo); $DbHost = $Uri.Host
$DbPort = if ($Uri.Port -gt 0) { $Uri.Port } else { 5432 }
$DbName = [Uri]::UnescapeDataString($Uri.AbsolutePath.TrimStart("/"))
$DbSchema = "public"
foreach ($pair in $Uri.Query.TrimStart("?").Split("&")) {
    if ($pair -like "schema=*") { $DbSchema = [Uri]::UnescapeDataString($pair.Substring(7)) }
}
foreach ($name in @($DbUser, $DbName, $DbSchema)) {
    if ($name -notmatch '^[A-Za-z_][A-Za-z0-9_]{0,62}$') { Stop-Setup "-DatabaseUrl: '$name' must be letters, digits and _ (user, database and schema names)" }
}
$DbOnThisMachine = $DbHost -in @("127.0.0.1", "localhost", "::1", "[::1]")
$SuperPassword = $null                       # asked once: for a new PostgreSQL server, then to make the user and database

# ------------------------------------------------------------------ 1. the programs
Write-Step "1. The programs this machine needs"
if ($NoInstall) { Write-Note "-NoInstall: nothing is installed; what is missing is listed at the end" }
elseif (-not $Winget) { Write-Note "winget is not on this machine: missing programs are listed at the end, to install by hand" }
if (-not $Python) { $Python = Find-Python }
if (-not $Python) { if (Install-Program "Python.Python.3.14" "Python 3.14") { $Python = Find-Python } }
if (-not $Python -or -not (Test-Path -LiteralPath $Python)) {
    Stop-Setup "Python 3.14 was not found. Install it from https://www.python.org/downloads/ (or give -Python <path to python.exe>)"
}
Write-Done "Python 3.14: $Python"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { [void](Install-Program "Git.Git" "git") }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Stop-Setup "git was not found: install it from https://git-scm.com/download/win" }
Write-Done "git: found"

if (-not (Test-Path -LiteralPath (Join-Path $SelfHeal "selfheal"))) {
    if ($SelfHealGit -and -not (Test-Path -LiteralPath $SelfHeal)) {
        Invoke-Native "git" @("clone", $SelfHealGit, $SelfHeal) "cloning the self-healing repository"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $SelfHeal "selfheal"))) {
        Stop-Setup "the self-healing repository is not in $SelfHeal (a folder holding its 'selfheal' package). Put it there, or give -SelfHeal <its folder> or -SelfHealGit <its git address>"
    }
}
Write-Done "self-healing: $SelfHeal"

if (-not $PgBin) { $PgBin = Find-PgBin }
if (-not $PgBin -and $CreateDatabase -and $DbOnThisMachine -and -not $NoInstall -and $Winget) {
    # PostgreSQL server and client tools on this machine. Its installer reads the superuser's password from an option
    # file (never a command line), written for this one install and removed right after.
    $SuperPassword = Get-Secret $PgSuperPasswordFile "Choose the password of the PostgreSQL superuser '$PgSuperUser' (new PostgreSQL server)" -confirm
    $options = Join-Path ([IO.Path]::GetTempPath()) ("valiqe-pg-" + [Guid]::NewGuid().ToString("N") + ".txt")
    [IO.File]::WriteAllLines($options, [string[]]@("superaccount=$PgSuperUser", "superpassword=$SuperPassword", "serverport=$DbPort"), (New-Object System.Text.UTF8Encoding $false))
    try {
        [void](Install-Program $PostgresPackage "PostgreSQL ($PostgresPackage)" @("--override", "--mode unattended --unattendedmodeui none --optionfile `"$options`""))
    } finally { Remove-Item -LiteralPath $options -Force -ErrorAction SilentlyContinue }
    $PgBin = Find-PgBin
}
$Psql = if ($PgBin) { Join-Path $PgBin "psql.exe" } else { "" }
if (-not $Psql -or -not (Test-Path -LiteralPath $Psql)) {
    if ($CreateDatabase) { Stop-Setup "the PostgreSQL client tools (psql) were not found: install PostgreSQL 16 or newer (https://www.postgresql.org/download/windows/) or give -PgBin <its bin folder>" }
    $Psql = ""; $PgBin = ""
    Write-Note "the PostgreSQL client tools were not found: the database cannot be checked here, and backups need pg_dump (give -PgBin, or set it later in Administration > Settings)"
    $Later.Add("Install the PostgreSQL client tools (pg_dump, pg_restore) for backups, and set their folder in Administration > Settings > storage.postgres_bin")
} else { Write-Done "PostgreSQL client tools: $PgBin" }

# command, winget package id, what it is for (said when it stays missing)
foreach ($tool in @(@("node", "OpenJS.NodeJS.LTS", "Node.js (current LTS): Playwright TypeScript/JavaScript frameworks and Robot Framework's Browser library run on it"),
                    @("ollama", "Ollama.Ollama", "Ollama, for the local model (then run this set-up again: it pulls the models)"),
                    @("claude", "Anthropic.ClaudeCode", "Claude Code, for the activities set to Claude"))) {
    if (-not (Get-Command $tool[0] -ErrorAction SilentlyContinue)) { [void](Install-Program $tool[1] $tool[0]) }
    if (Get-Command $tool[0] -ErrorAction SilentlyContinue) { Write-Done "$($tool[0]): found" }
    else { Write-Note "$($tool[0]) not found"; $Later.Add("Install " + $tool[2] + " (winget install --id " + $tool[1] + ")") }
}
if (Get-Command claude -ErrorAction SilentlyContinue) {
    $Later.Add("Sign in to Claude Code once, if not done yet: run  claude  and sign in with your Claude plan (no API key)")
}

# ------------------------------------------------------------------ 2. Python environment
Write-Step "2. Python environment and packages"
if (-not (Test-Path -LiteralPath $VenvPython)) { Invoke-Native $Python @("-m", "venv", $Venv) "making the Python environment" }
Write-Done "environment: $Venv"
Push-Location $Code
try {
    # the locked set first (every package with its hash), then the extras this installation needs from pyproject.toml,
    # the one list of dependencies (postgres: the PostgreSQL driver; robot: Robot Framework, already in the lock)
    Invoke-Native $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "-q", "--require-hashes", "-r", "requirements-lock-hashes.txt") "installing the locked packages"
    $extras = @("postgres")
    if ($Robot) { $extras += "robot" }
    Invoke-Native $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "-q", (".[" + ($extras -join ",") + "]")) "installing the extras of pyproject.toml ($($extras -join ', '))"
    Write-Done "packages installed (extras: $($extras -join ', '))"
    Invoke-Native $VenvPython @("-m", "playwright", "install", "chromium") "installing Chromium"
    Write-Done "Chromium installed"
    if ($Robot) {
        if (Get-Command node -ErrorAction SilentlyContinue) {
            Invoke-Native (Join-Path $Venv "Scripts\rfbrowser.exe") @("init") "rfbrowser init"
            Write-Done "Robot Framework and its Browser library installed"
        } else { $Later.Add("After installing Node.js: $Venv\Scripts\rfbrowser.exe init") }
    }
    if (Test-Path -LiteralPath (Join-Path $Code ".git")) {
        & git -C $Code config core.hooksPath tools/hooks
        Write-Done "secret check before a commit: on (tools/hooks)"
    }
} finally { Pop-Location }

# ------------------------------------------------------------------ 3. database, 4. home, 5. administrator
$Startup = Join-Path $HomeDir "data\startup.json"
if (Test-Path -LiteralPath $Startup) {
    Write-Step "3-5. Database, home and administrator"
    Write-Done "the home $HomeDir is made already: kept as it is (its database and administrators too)"
} else {
    Write-Step "3. Database"
    $DbPassword = Get-Secret $DbPasswordFile "Password for the database user '$DbUser'" -confirm:$CreateDatabase
    if ($CreateDatabase) {
        $superPassword = if ($SuperPassword) { $SuperPassword } else { Get-Secret $PgSuperPasswordFile "Password of the PostgreSQL superuser '$PgSuperUser' (used once, not kept)" }
        $SuperPassword = $null
        $quoted = $DbPassword.Replace("'", "''")
        $role = Invoke-Psql $PgSuperUser $superPassword "postgres" "SELECT count(*) FROM pg_roles WHERE rolname = '$DbUser';"
        if (-not $role.ok) { Stop-Setup "could not sign in to PostgreSQL at ${DbHost}:$DbPort as '$PgSuperUser' (see the message above)" }
        if ($role.out -eq "0") {
            $made = Invoke-Psql $PgSuperUser $superPassword "postgres" "CREATE ROLE `"$DbUser`" LOGIN PASSWORD '$quoted';"
            if (-not $made.ok) { Stop-Setup "could not make the database user '$DbUser'" }
            Write-Done "database user '$DbUser' made"
        } else { Write-Note "the database user '$DbUser' exists already: kept, with its own password (the one given must be it)" }
        $db = Invoke-Psql $PgSuperUser $superPassword "postgres" "SELECT count(*) FROM pg_database WHERE datname = '$DbName';"
        if ($db.out -eq "0") {
            $made = Invoke-Psql $PgSuperUser $superPassword "postgres" "CREATE DATABASE `"$DbName`" OWNER `"$DbUser`" ENCODING 'UTF8' TEMPLATE template0;"
            if (-not $made.ok) { Stop-Setup "could not make the database '$DbName'" }
            Write-Done "database '$DbName' made, owned by '$DbUser'"
        } else { Write-Note "the database '$DbName' exists already: used if it holds no tables" }
        $superPassword = $null
    }
    if ($Psql) {
        $tables = Invoke-Psql $DbUser $DbPassword $DbName "SELECT count(*) FROM pg_tables WHERE schemaname = '$DbSchema';"
        if (-not $tables.ok) { Stop-Setup "could not sign in to the database '$DbName' at ${DbHost}:$DbPort as '$DbUser' (see the message above)" }
        if ($tables.out -ne "0") { Stop-Setup "the database '$DbName' (schema '$DbSchema') already holds $($tables.out) table(s): another installation may be using it. Give an empty database, or another schema with ?schema=<name> in -DatabaseUrl" }
        Write-Done "signed in as '$DbUser': the database is empty"
    }

    Write-Step "4. Installation home"
    $env:QEIP_HOME = $HomeDir
    $address = "postgresql://" + [Uri]::EscapeDataString($DbUser) + ":" + [Uri]::EscapeDataString($DbPassword) + "@" + $DbHost + ":" + $DbPort + "/" + $DbName + $Uri.Query
    $env:QE_DATABASE_URL = $address          # for this one step: state_home keeps the password in the home's private file
    try { Invoke-Native $VenvPython @((Join-Path $Code "agent\src\state_home.py"), "--init") "making the installation home" }
    finally { Remove-Item Env:QE_DATABASE_URL -ErrorAction SilentlyContinue; $address = $null; $DbPassword = $null }

    Write-Step "5. First platform administrator"
    $env:SELFHEAL_REPO = $SelfHeal
    $adminArgs = @((Join-Path $Code "agent\intelligence\run_platform.py"), "create-admin", $AdminName)
    if ($AdminPasswordFile) { $adminArgs += @("--password-file", $AdminPasswordFile) }
    Push-Location $Code
    try { Invoke-Native $VenvPython $adminArgs "creating the administrator '$AdminName'" } finally { Pop-Location }
    Write-Done "administrator '$AdminName' created"
}

# ------------------------------------------------------------------ 6. local model
Write-Step "6. Local model (Ollama)"
# the names and the address come from the home's model_config.json (model_backend.py, its one reader), never from here
$env:QEIP_HOME = $HomeDir
$ErrorActionPreference = "Continue"
Push-Location $Code
try {
    $named = @(& $VenvPython -c "import sys; sys.path.insert(0, 'agent/src'); import model_backend as m; from urllib.parse import urlparse; print(urlparse(m.local_url()).hostname or ''); print(m.local_model()); print(m.embed_model())" 2>$null)
    $readOk = ($LASTEXITCODE -eq 0 -and $named.Count -ge 3)
} finally { Pop-Location; $ErrorActionPreference = "Stop" }
function Test-Ollama {
    $ErrorActionPreference = "Continue"
    & ollama list *> $null
    return ($LASTEXITCODE -eq 0)
}
if (-not $readOk) {
    Write-Note "the model names could not be read from the home's model_config.json"
    $Later.Add("Pull the models named in the home's model_config.json (local.model, local.embed_model): ollama pull <name>")
} else {
    $modelHost = ([string]$named[0]).Trim()
    $models = @(([string]$named[1]).Trim(), ([string]$named[2]).Trim()) | Where-Object { $_ } | Select-Object -Unique
    if ($modelHost -notin @("127.0.0.1", "localhost", "::1")) {
        Write-Note "the local model runs on $modelHost (model_config.json): pull $($models -join ' and ') there"
    } elseif ($NoInstall -or -not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        Write-Note "not pulled: $($models -join ', ')"
        foreach ($model in $models) { $Later.Add("ollama pull $model") }
    } else {
        if (-not (Test-Ollama)) {
            Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
            for ($i = 0; $i -lt 15 -and -not (Test-Ollama); $i++) { Start-Sleep -Seconds 2 }
        }
        foreach ($model in $models) {
            $ErrorActionPreference = "Continue"
            & ollama pull $model | Out-Host
            $pulled = ($LASTEXITCODE -eq 0)
            $ErrorActionPreference = "Stop"
            if ($pulled) { Write-Done "model $model ready" }
            else { Write-Note "could not pull $model"; $Later.Add("ollama pull $model") }
        }
    }
}

# ------------------------------------------------------------------ 7. start script
Write-Step "7. Start script"
$StartScript = Join-Path $HomeDir "start-valiqe.ps1"
function Format-Literal([string]$text) { "'" + $text.Replace("'", "''") + "'" }
$lines = @(
    "# BayOne VALIQE: starts this installation's portal (written by deploy\setup.ps1; run it again to rewrite this file).",
    "`$env:QEIP_HOME = $(Format-Literal $HomeDir)",
    "`$env:SELFHEAL_REPO = $(Format-Literal $SelfHeal)"
)
if ($PgBin) {
    $lines += "`$env:QE_POSTGRES_BIN = $(Format-Literal $PgBin)"
    $lines += "`$env:PATH = $(Format-Literal $PgBin) + ';' + `$env:PATH"
}
$lines += "Set-Location -LiteralPath $(Format-Literal $Code)"
$lines += "& $(Format-Literal $VenvPython) agent\intelligence\run_platform.py --port $Port"
Set-Content -LiteralPath $StartScript -Value $lines -Encoding UTF8
Write-Done $StartScript
if ($RegisterTask) {
    & (Join-Path $PSScriptRoot "valiqe-task.ps1") -StartScript $StartScript -User "$env:USERDOMAIN\$env:USERNAME"
    if ($?) { Write-Done "scheduled task 'BayOne VALIQE' starts the portal at sign-in" }
    else { Write-Note "the scheduled task was not registered (run this set-up again from an elevated PowerShell with -RegisterTask)" }
}

# ------------------------------------------------------------------ 8. start
$Url = "http://127.0.0.1:$Port"
if ($NoStart) {
    Write-Step "8. Start"
    Write-Done "not started (-NoStart)"
} else {
    Write-Step "8. Starting the portal"
    Start-Process powershell -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$StartScript`"") -WindowStyle Minimized
    $up = $false
    for ($i = 0; $i -lt 90 -and -not $up; $i++) {
        Start-Sleep -Seconds 2
        try { $up = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "$Url/api/health").StatusCode -eq 200 } catch { }
    }
    if ($up) { Write-Done "the portal answers at $Url" }
    else { Write-Note "the portal did not answer within 3 minutes: see the minimized window, or the logs in $HomeDir\data\logs" }
}

Write-Host ""
Write-Host "BayOne VALIQE is set up." -ForegroundColor Green
Write-Host "   open      $Url   (sign in as '$AdminName')"
Write-Host "   start     powershell -ExecutionPolicy Bypass -File `"$StartScript`""
Write-Host "   home      $HomeDir"
Write-Host "   next      add the project's frameworks on Administration > Frameworks (from their git repositories)"
foreach ($item in $Later) { Write-Host "   to do     $item" -ForegroundColor Yellow }
