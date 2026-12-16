$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Assert-Equal([string]$Actual, [string]$Expected, [string]$Message) {
    if ($Actual -cne $Expected) { throw "$Message`nExpected: $Expected`nActual:   $Actual" }
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$sourceScript = Join-Path $repoRoot 'scripts\update-quick-tunnel-url.ps1'
$tempBase = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath()).TrimEnd('\', '/')
$tempRoot = Join-Path $tempBase "paimon-tunnel-test-$([guid]::NewGuid().ToString('N'))"
$scriptsDir = Join-Path $tempRoot 'scripts'
[System.IO.Directory]::CreateDirectory($scriptsDir) | Out-Null
$testScript = Join-Path $scriptsDir 'update-quick-tunnel-url.ps1'
$envFile = Join-Path $tempRoot '.env.office'
$firstLog = Join-Path $tempRoot 'cloudflared.log'
$apiLog = Join-Path $tempRoot 'cloudflared-api.log'

try {
    Copy-Item -LiteralPath $sourceScript -Destination $testScript
    $originalEnv = @(
        'PAIMON_API_TOKEN=test-secret-do-not-print'
        'PAIMON_REALM_LINKS=personal=https://old-personal.trycloudflare.com/;office=https://keep-office.example/;lab=https://keep-lab.example/'
        'LLM_BASE_URL=https://keep-llm.example/v1'
    ) -join "`r`n"
    [System.IO.File]::WriteAllText($envFile, $originalEnv, [System.Text.UTF8Encoding]::new($false))

    @(
        'retry https://first.trycloudflare.com'
        'old route https://stale.trycloudflare.com'
        'current route https://latest.trycloudflare.com'
    ) | Set-Content -LiteralPath $firstLog -Encoding utf8

    $output = & $testScript -Realm office -Key PAIMON_REALM_LINKS -LinkRealm personal -LogPath $firstLog
    $updated = Get-Content -LiteralPath $envFile -Raw
    if ($updated -notmatch 'PAIMON_REALM_LINKS=personal=https://latest\.trycloudflare\.com/;office=https://keep-office\.example/;lab=https://keep-lab\.example/') {
        throw 'The helper did not select the last URL or preserve the other semicolon-delimited links.'
    }
    if ($updated -notmatch 'PAIMON_API_TOKEN=test-secret-do-not-print') {
        throw 'The helper changed the unrelated API token setting.'
    }
    Assert-Equal (Get-Content -LiteralPath "$envFile.bak" -Raw) $originalEnv 'The backup did not preserve the original env file.'
    if (($output -join "`n") -notmatch 'https://latest\.trycloudflare\.com') {
        throw 'The helper output did not report the last quick-tunnel URL.'
    }

    @(
        'old route https://valid.trycloudflare.com'
        'Cloudflare API https://api.trycloudflare.com'
    ) | Set-Content -LiteralPath $apiLog -Encoding utf8
    $rejectedApiHost = $false
    try {
        & $testScript -Realm office -Key PAIMON_REALM_LINKS -LinkRealm personal -LogPath $apiLog -DryRun | Out-Null
    } catch {
        $rejectedApiHost = $true
    }
    if (-not $rejectedApiHost) { throw 'The helper accepted api.trycloudflare.com as the tunnel URL.' }

    Write-Output 'PASS: last URL selected; semicolon links preserved; api.trycloudflare.com rejected.'
} finally {
    if (Test-Path -LiteralPath $tempRoot) {
        $resolvedTempRoot = [System.IO.Path]::GetFullPath($tempRoot)
        $resolvedTempParent = [System.IO.Path]::GetFullPath((Split-Path -Parent $resolvedTempRoot)).TrimEnd('\', '/')
        if ($resolvedTempParent -cne $tempBase -or (Split-Path -Leaf $resolvedTempRoot) -notmatch '^paimon-tunnel-test-[a-f0-9]{32}$') {
            throw "Refusing to remove an unexpected test directory: $resolvedTempRoot"
        }
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
}
