$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$serverName = 'screen_share'
$marker = 'codex-screen-share-2'
if ($env:CODEX_HOME) {
    if (-not [IO.Path]::IsPathRooted($env:CODEX_HOME)) { throw 'CODEX_HOME 必須是絕對路徑。' }
    $codexRoot = [IO.Path]::GetFullPath($env:CODEX_HOME)
} else {
    $codexRoot = Join-Path $env:USERPROFILE '.codex'
}
$skillRoot = Join-Path $codexRoot 'skills'
$target = Join-Path $codexRoot 'screen-share'
$skillDir = Join-Path $skillRoot 'codex-screen-share'
$serverScript = Join-Path $target 'server\mcp_server.py'

function Find-CodexExecutable {
    $cli = Get-Command codex.exe,codex.cmd -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cli) { return $cli.Source }
    if (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue) {
        $app = Get-AppxPackage -Name 'OpenAI.Codex' | Select-Object -First 1
        if ($app) {
            $embedded = Join-Path $app.InstallLocation 'app\resources\codex.exe'
            if (Test-Path -LiteralPath $embedded -PathType Leaf) { return $embedded }
        }
    }
    throw '找不到 Codex CLI。請先安裝或更新 Windows 版 Codex，確認能執行 codex mcp list。'
}

function Get-ScreenShareRegistration {
    $json = & $codex mcp list --json
    if ($LASTEXITCODE -ne 0) { throw '無法讀取 Codex MCP 設定。' }
    $servers = ($json -join [Environment]::NewLine) | ConvertFrom-Json
    return $servers | Where-Object { $_.name -eq $serverName }
}

function Assert-PackageDirectory([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    if ((Get-Item -Force -LiteralPath $Path).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "安裝路徑是連結，未變更 $Path"
    }
    $file = Join-Path $Path '.screen-share-owner'
    if (-not (Test-Path -LiteralPath $file) -or (Get-Content -LiteralPath $file -Raw).Trim() -ne $marker) {
        throw "目錄已存在且非本安裝程式建立，未變更 $Path"
    }
}

function Assert-ScreenShareRegistration($Entry) {
    if ($Entry -and ($Entry.transport.type -ne 'stdio' -or $Entry.transport.args[-1] -ne $serverScript)) {
        throw '已有其他同名的 screen_share MCP 服務，未更動其設定。'
    }
}

$codex = Find-CodexExecutable
$env:CODEX_HOME = $codexRoot
if (-not (Test-Path -LiteralPath $codexRoot)) { New-Item -ItemType Directory -Path $codexRoot | Out-Null }
Push-Location -LiteralPath $codexRoot
try {
    $registration = Get-ScreenShareRegistration
    Assert-ScreenShareRegistration $registration
    Assert-PackageDirectory $target
    Assert-PackageDirectory $skillDir
    foreach ($folder in 'server','state','server\__pycache__') {
        $sub = Join-Path $target $folder
        if ((Test-Path -LiteralPath $sub) -and ((Get-Item -LiteralPath $sub -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "請先移除安裝路徑中的連結 $sub"
        }
    }
} finally { Pop-Location }
