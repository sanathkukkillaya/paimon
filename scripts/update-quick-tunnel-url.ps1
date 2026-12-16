#Requires -Version 5.1
<#
.SYNOPSIS
Update one URL setting in a realm env file from a cloudflared quick-tunnel log.

.EXAMPLE
.\scripts\update-quick-tunnel-url.ps1 -Realm office -Key PAIMON_REALM_LINKS -LinkRealm personal -LogPath data\realms\office\logs\cloudflared.log

.EXAMPLE
.\scripts\update-quick-tunnel-url.ps1 -Realm personal -Key LLM_BASE_URL -LogPath data\realms\personal\logs\ollama-tunnel.log -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z0-9][a-z0-9_-]*$')]
    [string]$Realm,

    [Parameter(Mandatory = $true)]
    [ValidateSet('PAIMON_REALM_LINKS', 'LLM_BASE_URL')]
    [string]$Key,

    [ValidatePattern('^[a-z0-9][a-z0-9_-]*$')]
    [string]$LinkRealm,

    [Parameter(Mandatory = $true)]
    [string]$LogPath,

    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Key -eq 'PAIMON_REALM_LINKS') {
    if ([string]::IsNullOrWhiteSpace($LinkRealm)) {
        throw '-LinkRealm is required when updating PAIMON_REALM_LINKS.'
    }
    if ($LinkRealm -eq $Realm) {
        throw '-LinkRealm must name the other realm.'
    }
} elseif (-not [string]::IsNullOrWhiteSpace($LinkRealm)) {
    throw '-LinkRealm can only be used with PAIMON_REALM_LINKS.'
}

$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$EnvFile = Join-Path $Root ".env.$Realm"
$ResolvedLogPath = if ([System.IO.Path]::IsPathRooted($LogPath)) { $LogPath } else { Join-Path $Root $LogPath }
if (-not (Test-Path -LiteralPath $ResolvedLogPath -PathType Leaf)) {
    throw 'cloudflared log file was not found.'
}
if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) {
    throw "Realm config not found: .env.$Realm"
}

$log = Get-Content -LiteralPath $ResolvedLogPath -Raw -ErrorAction Stop
$urlMatches = [regex]::Matches($log, 'https://[a-zA-Z0-9-]+\.trycloudflare\.com(?![a-zA-Z0-9.-])')
if ($urlMatches.Count -eq 0) {
    throw 'No HTTPS quick-tunnel URL was found in the cloudflared log.'
}
$tunnelUrl = $urlMatches[$urlMatches.Count - 1].Value
$uri = $null
if (-not [Uri]::TryCreate($tunnelUrl, [UriKind]::Absolute, [ref]$uri) -or
    $uri.Scheme -ne 'https' -or
    $uri.Host -notmatch '^[a-zA-Z0-9-]+\.trycloudflare\.com$' -or
    $uri.Host -ieq 'api.trycloudflare.com' -or
    $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment) {
    throw 'The captured URL failed HTTPS trycloudflare.com validation.'
}

$content = [System.IO.File]::ReadAllText($EnvFile)
$keyPattern = "(?m)^[ \t]*$([regex]::Escape($Key))[ \t]*=(.*)$"
$keyMatches = [regex]::Matches($content, $keyPattern)
if ($keyMatches.Count -ne 1) {
    throw "Expected exactly one $Key setting in .env.$Realm; found $($keyMatches.Count)."
}

$newValue = if ($Key -eq 'LLM_BASE_URL') {
    "$tunnelUrl/v1"
} else {
    $links = @($keyMatches[0].Groups[1].Value.Trim().Trim('"').Trim("'").Split(';'))
    $linkMatches = @()
    for ($i = 0; $i -lt $links.Count; $i++) {
        if ($links[$i].Trim() -match "^$([regex]::Escape($LinkRealm))=") { $linkMatches += $i }
    }
    if ($linkMatches.Count -ne 1) {
        throw "Expected exactly one $LinkRealm entry in PAIMON_REALM_LINKS; found $($linkMatches.Count)."
    }
    $links[$linkMatches[0]] = "$LinkRealm=$tunnelUrl/"
    $links -join ';'
}

$replacement = "$Key=$newValue"
$updatedContent = [regex]::Replace($content, $keyPattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $replacement }, 1)
$backupPath = "$EnvFile.bak"
if ($DryRun) {
    Write-Output "Dry run: would back up .env.$Realm to .env.$Realm.bak and update $Key."
} else {
    Copy-Item -LiteralPath $EnvFile -Destination $backupPath -Force
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($EnvFile, $updatedContent, $utf8NoBom)
    Write-Output "Updated $Key in .env.$Realm (backup: .env.$Realm.bak)."
}
Write-Output "Captured quick-tunnel URL: $tunnelUrl"
