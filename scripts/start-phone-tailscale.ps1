#Requires -Version 5.1
<#
.SYNOPSIS
Start Paimon's private PWA and expose only this loopback listener on your Tailscale tailnet.

.DESCRIPTION
Uses Tailscale Serve (never Tailscale Funnel). Paimon itself remains bound to
127.0.0.1. No LAN bind, public tunnel, provider API key reuse, or service-worker
API cache is configured. Requires Tailscale on this PC and your phone, with
MagicDNS and tailnet HTTPS certificates enabled. Keep Tailscale ACLs restrictive.

.EXAMPLE
.\scripts\start-phone-tailscale.ps1 -Realm personal
#>
[CmdletBinding()]
param(
    [ValidatePattern('^[a-z0-9][a-z0-9_-]*$')]
    [string]$Realm = "personal",

    [ValidateRange(1, 65535)]
    [int]$Port = 8765,

    [switch]$NoStartPwa
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$EnvFile = Join-Path $Root ".env.$Realm"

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

function Test-PwaReady {
    $token = Get-DotEnvValue -Path $EnvFile -Name "PAIMON_API_TOKEN"
    if (-not $token) { return $false }
    try {
        $response = Invoke-WebRequest `
            -Uri "http://127.0.0.1:$Port/api/realm" `
            -Headers @{ Authorization = "Bearer $token" } `
            -UseBasicParsing -TimeoutSec 2
        if ($response.StatusCode -ne 200) { return $false }
        $body = $response.Content | ConvertFrom-Json
        return ([string]$body.realm -eq $Realm)
    } catch {
        return $false
    }
}

if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) {
    throw "Create $EnvFile first (copy .env.example), then enable this realm. No secrets were printed."
}

$tailscale = Get-Command tailscale -ErrorAction SilentlyContinue
if ($null -eq $tailscale) {
    throw @"
Tailscale CLI is not installed on this PC.
Install Tailscale on Windows and your phone, sign both into the same private tailnet,
enable MagicDNS and HTTPS certificates in Tailscale admin, then run this script.
No phone transport was started; Paimon remains loopback-only.
"@
}

# Capture status without echoing any private node/network metadata on errors.
$statusJson = & $tailscale.Source status --json 2>$null
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($statusJson -join "`n"))) {
    throw "Tailscale is installed but not connected. Run 'tailscale up', sign in, and retry. No transport was started."
}
$status = ($statusJson -join "`n") | ConvertFrom-Json
if ([string]$status.BackendState -ne "Running") {
    throw "Tailscale backend is not Running. Run 'tailscale up', complete sign-in, and retry."
}
$dnsName = [string]$status.Self.DNSName
$dnsName = $dnsName.TrimEnd('.')
if ([string]::IsNullOrWhiteSpace($dnsName)) {
    throw "Tailscale MagicDNS name is unavailable. Enable MagicDNS in Tailscale admin and retry."
}
$PhoneUrl = "https://$dnsName/"

if ([string]::IsNullOrWhiteSpace((Get-DotEnvValue -Path $EnvFile -Name "PAIMON_API_TOKEN"))) {
    Set-DotEnvValue -Path $EnvFile -Name "PAIMON_API_TOKEN" -Value (New-UrlSafeToken)
    Write-Output "Generated a random PAIMON_API_TOKEN in $EnvFile; its value was not printed."
}

Set-DotEnvValue -Path $EnvFile -Name "PAIMON_PWA_ENABLED" -Value "true"
Set-DotEnvValue -Path $EnvFile -Name "PAIMON_TOKEN_AUTH_ENABLED" -Value "true"
Set-DotEnvValue -Path $EnvFile -Name "PAIMON_PRIVATE_TRANSPORT_ENABLED" -Value "true"

# Configure only Tailscale Serve. Never invoke Tailscale Funnel or reset shared Serve config.
& $tailscale.Source serve --https=443 --bg "http://127.0.0.1:$Port"
if ($LASTEXITCODE -ne 0) {
    throw "Tailscale Serve could not configure private HTTPS. Check Tailscale HTTPS/MagicDNS/ACL settings. No Funnel/public tunnel was started."
}

if (Test-PwaReady) {
    Write-Output "Paimon PWA server is already ready on loopback."
} elseif ($NoStartPwa) {
    throw "Paimon is not listening. Start pwa_server.py separately or rerun without -NoStartPwa. Tailscale Serve points at port $Port."
} else {
    $Python = Join-Path $Root "venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $PythonCommand) { throw "No Paimon venv or Python interpreter found." }
        $Python = $PythonCommand.Source
    }

    $LogDir = Join-Path $Root "data\realms\$Realm\logs"
    [System.IO.Directory]::CreateDirectory($LogDir) | Out-Null
    $LogPath = Join-Path $LogDir "pwa-server.log"
    $ErrorLogPath = Join-Path $LogDir "pwa-server-error.log"

    Start-Process `
        -FilePath $Python `
        -ArgumentList @("pwa_server.py", "--realm", $Realm, "--port", [string]$Port) `
        -WorkingDirectory $Root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $LogPath `
        -RedirectStandardError $ErrorLogPath `
        -PassThru | Out-Null

    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    while ([DateTime]::UtcNow -lt $deadline) {
        if (Test-PwaReady) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not (Test-PwaReady)) {
        throw "Paimon PWA server did not start. Check $LogPath and $ErrorLogPath; no secrets were printed. Tailscale Serve currently points at loopback port $Port."
    }
}

Write-Output "Private phone URL: $PhoneUrl"
Write-Output "On your phone, install/open this page over Tailscale and enter PAIMON_API_TOKEN from $EnvFile."
Write-Output "Do not enable Tailscale Funnel. The token stays in this browser tab; it is not reused from an LLM provider."
Write-Output "To remove Paimon's root mapping, run: tailscale serve --https=443 off"
Write-Output "To revoke device access, remove/log out the phone in Tailscale, rotate PAIMON_API_TOKEN in $EnvFile, restart Paimon PWA, and clear this tab's Lock/token."
