#Requires -Version 5.1
<#
.SYNOPSIS
Start Paimon's loopback PWA and expose it via a stable Cloudflare Named Tunnel.

.DESCRIPTION
Paimon remains bound to 127.0.0.1 only. cloudflared creates an outbound-only
tunnel to Cloudflare's edge, forwarding HTTPS traffic from your owned domain
to your loopback server. Unlike quick tunnels (random trycloudflare.com URLs
that change each restart), a named tunnel gives you a stable URL such as
https://paimon-personal.yourdomain.com/.

This launcher validates the domain and renders a realm-scoped cloudflared
ingress config at data\realms\<realm>\cloudflared-named.yml pointing only to
http://127.0.0.1:<port> with an http_status:404 catch-all.

Prerequisites:
  - cloudflared installed and on PATH: https://github.com/cloudflare/cloudflared
  - cloudflared tunnel login (one-time browser auth)
  - A domain you own and manage on Cloudflare (free tier works)

.EXAMPLE
.\scripts\start-phone-cloudflared-named.ps1 -Realm personal -TunnelName paimon-personal -Domain paimon-personal.yourdomain.com
#>
[CmdletBinding()]
param(
    [ValidatePattern('^[a-z0-9][a-z0-9_-]*$')]
    [string]$Realm = "personal",

    [ValidateRange(1, 65535)]
    [int]$Port = 8765,

    [Parameter(Mandatory = $true)]
    [string]$TunnelName,

    [Parameter(Mandatory = $true)]
    [string]$Domain
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$EnvFile = Join-Path $Root ".env.$Realm"
$TokensFile = Join-Path $Root "data\realms\$Realm\tokens.json"

function Set-DotEnvValue {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Value
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Realm config not found: $Path"
    }

    $content = [System.IO.File]::ReadAllText($Path)
    $newLine = if ($content.Contains("`r`n")) { "`r`n" } else { "`n" }
    $pattern = "(?m)^[ \t]*$([regex]::Escape($Name))[ \t]*=.*$"
    $regex = [regex]::new($pattern)
    $replacement = "$Name=$Value"

    if ($regex.IsMatch($content)) {
        $content = $regex.Replace($content, $replacement, 1)
    } else {
        if ($content.Length -gt 0 -and -not $content.EndsWith("`n")) {
            $content += $newLine
        }
        $content += "$replacement$newLine"
    }

    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $content, $utf8NoBom)
}

function Get-DotEnvValue {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Name
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return "" }
    $content = [System.IO.File]::ReadAllText($Path)
    $pattern = "(?m)^[ \t]*$([regex]::Escape($Name))[ \t]*=(.*)$"
    $match = [regex]::Match($content, $pattern)
    if (-not $match.Success) { return "" }
    return $match.Groups[1].Value.Trim().Trim('"').Trim("'")
}

function New-UrlSafeToken {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function Test-HasActiveDeviceTokens {
    param([Parameter(Mandatory = $true)][string]$PythonExe)
    if (-not (Test-Path -LiteralPath $TokensFile -PathType Leaf)) { return $false }
    try {
        $json = & $PythonExe "pwa_server.py" "tokens" "list" "--realm" $Realm "--status" "active" "--json" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $json) { return $false }
        $parsed = ($json -join "`n") | ConvertFrom-Json
        return ($parsed.tokens.Count -gt 0)
    } catch {
        return $false
    }
}

function Test-PwaReady {
    $token = Get-DotEnvValue -Path $EnvFile -Name "PAIMON_API_TOKEN"
    try {
        if ($token) {
            $response = Invoke-WebRequest `
                -Uri "http://127.0.0.1:$Port/api/realm" `
                -Headers @{ Authorization = "Bearer $token" } `
                -UseBasicParsing -TimeoutSec 2
            if ($response.StatusCode -ne 200) { return $false }
            $body = $response.Content | ConvertFrom-Json
            return ([string]$body.realm -eq $Realm)
        }
        $manifestResp = Invoke-WebRequest `
            -Uri "http://127.0.0.1:$Port/manifest.webmanifest" `
            -UseBasicParsing -TimeoutSec 2
        return ($manifestResp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

# --- Validate realm config exists ---
if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) {
    throw "Create $EnvFile first (copy .env.example). No secrets were printed."
}

# --- Locate Python ---
$Python = Join-Path $Root "venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $PythonCommand) { throw "No Paimon venv or Python interpreter found." }
    $Python = $PythonCommand.Source
}

# --- Validate cloudflared is available ---
$cloudflared = Get-Command cloudflared -ErrorAction SilentlyContinue
if ($null -eq $cloudflared) {
    throw @"
cloudflared is not installed or not on PATH.
Download it from: https://github.com/cloudflare/cloudflared/releases
Place cloudflared.exe on your PATH (e.g. C:\Windows\cloudflared.exe), then run:
  cloudflared tunnel login
"@
}

# --- Validate domain / tunnel config early via Celestia transport validator ---
$Domain = $Domain.Trim().TrimEnd('.').ToLowerInvariant()
$TunnelName = $TunnelName.Trim()
& $Python "pwa_server.py" "transport" "cloudflare-config" `
    "--realm" $Realm "--tunnel-name" $TunnelName "--domain" $Domain "--port" ([string]$Port) | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Named tunnel configuration failed validation (domain must be a stable owned hostname, not trycloudflare.com)."
}

# --- Ensure bootstrap PAIMON_API_TOKEN or active device tokens exist ---
$hasBootstrap = -not [string]::IsNullOrWhiteSpace((Get-DotEnvValue -Path $EnvFile -Name "PAIMON_API_TOKEN"))
if (-not $hasBootstrap -and -not (Test-HasActiveDeviceTokens -PythonExe $Python)) {
    Set-DotEnvValue -Path $EnvFile -Name "PAIMON_API_TOKEN" -Value (New-UrlSafeToken)
    Write-Output "Generated a bootstrap PAIMON_API_TOKEN in $EnvFile; its value was not printed."
}

# --- Enable PWA + token auth + private transport ---
Set-DotEnvValue -Path $EnvFile -Name "PAIMON_PWA_ENABLED" -Value "true"
Set-DotEnvValue -Path $EnvFile -Name "PAIMON_TOKEN_AUTH_ENABLED" -Value "true"
Set-DotEnvValue -Path $EnvFile -Name "PAIMON_PRIVATE_TRANSPORT_ENABLED" -Value "true"

# --- Start Paimon PWA server on loopback ---
$LogDir = Join-Path $Root "data\realms\$Realm\logs"
[System.IO.Directory]::CreateDirectory($LogDir) | Out-Null
$LogPath = Join-Path $LogDir "pwa-server.log"
$ErrorLogPath = Join-Path $LogDir "pwa-server-error.log"

$PwaProc = $null
if (Test-PwaReady) {
    Write-Output "Paimon PWA server is already ready on http://127.0.0.1:$Port/"
} else {
    $PwaProc = Start-Process `
        -FilePath $Python `
        -ArgumentList @("pwa_server.py", "--realm", $Realm, "--port", [string]$Port) `
        -WorkingDirectory $Root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $LogPath `
        -RedirectStandardError $ErrorLogPath `
        -PassThru

    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    while ([DateTime]::UtcNow -lt $deadline) {
        if (Test-PwaReady) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not (Test-PwaReady)) {
        throw "Paimon PWA server did not start. Check $LogPath and $ErrorLogPath."
    }
    Write-Output "Paimon PWA server ready on http://127.0.0.1:$Port/"
}

# --- Ensure the named tunnel exists and resolve its UUID/credentials file ---
$tunnelId = ""
try {
    $tunnels = & $cloudflared.Source tunnel list --output json 2>$null | ConvertFrom-Json -ErrorAction SilentlyContinue
    if (-not $tunnels) {
        $tunnels = & $cloudflared.Source tunnel list --json 2>$null | ConvertFrom-Json -ErrorAction SilentlyContinue
    }
    if ($tunnels) {
        foreach ($t in $tunnels) {
            $candidateName = if ($t.PSObject.Properties['name']) { [string]$t.name } elseif ($t.PSObject.Properties['Name']) { [string]$t.Name } else { "" }
            if ($candidateName -eq $TunnelName) {
                if ($t.PSObject.Properties['id'] -and $t.id) { $tunnelId = [string]$t.id }
                elseif ($t.PSObject.Properties['ID'] -and $t.ID) { $tunnelId = [string]$t.ID }
                break
            }
        }
    }
} catch {}

if (-not $tunnelId) {
    Write-Output "Creating named tunnel '$TunnelName'..."
    & $cloudflared.Source tunnel create $TunnelName | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create cloudflared tunnel '$TunnelName'. Ensure you ran 'cloudflared tunnel login'."
    }
    Write-Output "Named tunnel '$TunnelName' created."
    try {
        $tunnels = & $cloudflared.Source tunnel list --output json 2>$null | ConvertFrom-Json -ErrorAction SilentlyContinue
        if (-not $tunnels) {
            $tunnels = & $cloudflared.Source tunnel list --json 2>$null | ConvertFrom-Json -ErrorAction SilentlyContinue
        }
        if ($tunnels) {
            foreach ($t in $tunnels) {
                $candidateName = if ($t.PSObject.Properties['name']) { [string]$t.name } elseif ($t.PSObject.Properties['Name']) { [string]$t.Name } else { "" }
                if ($candidateName -eq $TunnelName) {
                    if ($t.PSObject.Properties['id'] -and $t.id) { $tunnelId = [string]$t.id }
                    elseif ($t.PSObject.Properties['ID'] -and $t.ID) { $tunnelId = [string]$t.ID }
                    break
                }
            }
        }
    } catch {}
}

$credsArgs = @()
if ($tunnelId) {
    $candidateCreds = Join-Path $env:USERPROFILE ".cloudflared\$tunnelId.json"
    if (Test-Path -LiteralPath $candidateCreds -PathType Leaf) {
        $credsArgs = @("--credentials-file", $candidateCreds)
    }
}

$TunnelConfigPath = (& $Python "pwa_server.py" "transport" "cloudflare-config" `
    "--realm" $Realm "--tunnel-name" $TunnelName "--domain" $Domain "--port" ([string]$Port) `
    @credsArgs "--write").Trim()
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $TunnelConfigPath -PathType Leaf)) {
    throw "Failed to write validated cloudflared config for realm '$Realm'."
}

# --- Route DNS: Domain -> Tunnel ---
Write-Output "Routing $Domain -> tunnel '$TunnelName'..."
& $cloudflared.Source tunnel route dns $TunnelName $Domain | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Warning "DNS route may already exist or failed. Continuing; check Cloudflare dashboard if $Domain does not resolve."
}

# --- Run the named tunnel with explicit loopback-only ingress config ---
$TunnelLogPath = Join-Path $LogDir "cloudflared-named.log"
$TunnelStdoutLogPath = Join-Path $LogDir "cloudflared-named-stdout.log"
Write-Output ""
Write-Output "=============================================="
Write-Output "  STABLE PHONE URL: https://$Domain/"
Write-Output "=============================================="
Write-Output ""
Write-Output "Ingress config: $TunnelConfigPath"
Write-Output "On your phone, open: https://$Domain/"
Write-Output "Issue a per-device revocable token for your phone:"
Write-Output "  .\venv\Scripts\python.exe .\pwa_server.py tokens issue --realm $Realm --label `"My Phone`""
Write-Output "(Or pair from the PWA Devices tab using your bootstrap token.)"
Write-Output ""
Write-Output "Paimon remains bound to loopback only (127.0.0.1:$Port)."
Write-Output "cloudflared makes outbound-only connections to Cloudflare."
Write-Output ""
Write-Output "Press Ctrl+C to stop."

$CfProc = Start-Process `
    -FilePath $cloudflared.Source `
    -ArgumentList @("tunnel", "--config", $TunnelConfigPath, "run", $TunnelName) `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput $TunnelStdoutLogPath `
    -RedirectStandardError $TunnelLogPath `
    -PassThru

try {
    while ($true) {
        Start-Sleep -Seconds 5
        if (($PwaProc -and $PwaProc.HasExited) -or $CfProc.HasExited) {
            Write-Output "A child process exited. Shutting down."
            break
        }
    }
} finally {
    if ($CfProc -and -not $CfProc.HasExited) { $CfProc.Kill() | Out-Null }
    if ($PwaProc -and -not $PwaProc.HasExited) { $PwaProc.Kill() | Out-Null }
}
