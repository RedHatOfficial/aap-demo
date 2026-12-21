[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$module = Import-Module (Join-Path $repoRoot 'powershell/native/AapDemo.psm1') -Force -PassThru

& $module {
  foreach ($value in @('', '0', 'false', 'no', 'off', 'invalid')) {
    if (Test-AapAoForce -Setting $value) { throw "Unexpected reset for FORCE=$value" }
  }
  foreach ($value in @('1', 'True', ' YES ', 'on')) {
    if (-not (Test-AapAoForce -Setting $value)) { throw "Missing reset for FORCE=$value" }
  }
  if (-not (Test-AapAoForce -ScriptArgs @('--force') -Setting '0')) {
    throw 'Explicit --force should take precedence'
  }
}

$tempDir = Join-Path ([IO.Path]::GetTempPath()) ("aap-ao-db-test-{0}" -f ([guid]::NewGuid().ToString('N')))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null

try {
  # 1. Fresh install creates all 4 database Secrets + admin Secret with matching password
  $freshOutcome = & $module {
    param($StateDir)
    $originalStatePath = ${function:script:Get-AapAoStatePath}
    $originalKubectl = ${function:script:Invoke-AapKubectlNative}
    $script:Applied = @()
    function script:Get-AapAoStatePath { return Join-Path $StateDir 'state-fresh.json' }
    function script:Invoke-AapKubectlNative {
      param([string[]]$Arguments, [switch]$AllowFailure)
      $line = $Arguments -join ' '
      if ($line -like 'get secret *') {
        return [pscustomobject]@{ Success = $false; Stdout = ''; Stderr = '' }
      }
      if ($line -like 'get pvc/data-orchestrator-postgres-0 *') {
        return [pscustomobject]@{ Success = $true; Stdout = ''; Stderr = '' }
      }
      if ($line -like 'apply -f *') {
        $json = Get-Content -LiteralPath $Arguments[2] -Raw | ConvertFrom-Json
        $script:Applied += $json
        return [pscustomobject]@{ Success = $true; Stdout = ''; Stderr = '' }
      }
      throw "Unexpected kubectl command: $line"
    }
    try {
      Ensure-AapAoDatabaseSecrets -Namespace 'automation-orchestrator'
      return $script:Applied
    } finally {
      ${function:script:Get-AapAoStatePath} = $originalStatePath
      ${function:script:Invoke-AapKubectlNative} = $originalKubectl
    }
  } $tempDir

  $expectedSecrets = @(
    'orchestrator-postgres-secret',
    'temporal-postgres-secret',
    'temporal-visibility-postgres-secret',
    'automation-orchestrator-execution-plane-database'
  )
  $dbSecrets = @($freshOutcome | Where-Object { $_.type -eq 'kubernetes.io/basic-auth' })
  if ($dbSecrets.Count -ne 4) { throw "Expected 4 database secrets, got $($dbSecrets.Count)" }
  $names = @($dbSecrets | ForEach-Object { $_.metadata.name })
  foreach ($expected in $expectedSecrets) {
    if ($names -notcontains $expected) { throw "Missing database secret: $expected" }
  }
  $passwords = @($dbSecrets | ForEach-Object { $_.stringData.password } | Select-Object -Unique)
  if ($passwords.Count -ne 1 -or -not $passwords[0]) { throw 'Database secrets must share one non-empty password' }

  # 2. Retained cluster secret password is reused even without local state
  $reuseOutcome = & $module {
    param($StateDir)
    $originalStatePath = ${function:script:Get-AapAoStatePath}
    $originalKubectl = ${function:script:Invoke-AapKubectlNative}
    $script:Applied = @()
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('kept-password'))
    $script:Encoded = $encoded
    function script:Get-AapAoStatePath { return Join-Path $StateDir 'state-reuse.json' }
    function script:Invoke-AapKubectlNative {
      param([string[]]$Arguments, [switch]$AllowFailure)
      $line = $Arguments -join ' '
      if ($line -like 'get secret orchestrator-postgres-secret *') {
        return [pscustomobject]@{ Success = $true; Stdout = $script:Encoded; Stderr = '' }
      }
      if ($line -like 'get secret automation-orchestrator-initial-admin-password *') {
        return [pscustomobject]@{ Success = $false; Stdout = ''; Stderr = '' }
      }
      if ($line -like 'apply -f *') {
        $json = Get-Content -LiteralPath $Arguments[2] -Raw | ConvertFrom-Json
        $script:Applied += $json
        return [pscustomobject]@{ Success = $true; Stdout = ''; Stderr = '' }
      }
      throw "Unexpected kubectl command: $line"
    }
    try {
      Ensure-AapAoDatabaseSecrets -Namespace 'automation-orchestrator'
      return $script:Applied
    } finally {
      ${function:script:Get-AapAoStatePath} = $originalStatePath
      ${function:script:Invoke-AapKubectlNative} = $originalKubectl
    }
  } $tempDir

  $epSecret = $reuseOutcome | Where-Object { $_.metadata.name -eq 'automation-orchestrator-execution-plane-database' } | Select-Object -First 1
  if (-not $epSecret) { throw 'Missing automation-orchestrator-execution-plane-database secret' }
  if ($epSecret.stringData.database -ne 'execution_plane') { throw "Expected database 'execution_plane', got '$($epSecret.stringData.database)'" }
  if ($epSecret.stringData.password -ne 'kept-password') { throw "Expected reused password 'kept-password', got '$($epSecret.stringData.password)'" }

  # 3. Retained PVC without orchestrator-postgres-secret fails closed
  $failOutcome = & $module {
    param($StateDir)
    $originalStatePath = ${function:script:Get-AapAoStatePath}
    $originalKubectl = ${function:script:Invoke-AapKubectlNative}
    function script:Get-AapAoStatePath { return Join-Path $StateDir 'state-missing.json' }
    function script:Invoke-AapKubectlNative {
      param([string[]]$Arguments, [switch]$AllowFailure)
      $line = $Arguments -join ' '
      if ($line -like 'get secret *') {
        return [pscustomobject]@{ Success = $false; Stdout = ''; Stderr = '' }
      }
      if ($line -like 'get pvc/data-orchestrator-postgres-0 *') {
        return [pscustomobject]@{ Success = $true; Stdout = 'persistentvolumeclaim/data-orchestrator-postgres-0'; Stderr = '' }
      }
      throw "Unexpected kubectl command: $line"
    }
    try {
      Ensure-AapAoDatabaseSecrets -Namespace 'automation-orchestrator'
      return $false
    } catch {
      return $true
    } finally {
      ${function:script:Get-AapAoStatePath} = $originalStatePath
      ${function:script:Invoke-AapKubectlNative} = $originalKubectl
    }
  } $tempDir
  if (-not $failOutcome) { throw 'Expected Ensure-AapAoDatabaseSecrets to fail when PVC exists without secret' }

  # 4. Ensure-AapAoPostgres creates execution_plane once on retry and is idempotent
  $dbCreateCalls = & $module {
    $originalKubectl = ${function:script:Invoke-AapKubectlNative}
    $originalSetting = ${function:script:Get-AapAoSetting}
    $originalClass = ${function:script:Get-AapAoPostgresStorageClass}
    $originalImage = ${function:script:Get-AapAoPostgresImage}
    $originalSize = ${function:script:Get-AapAoPostgresStorageSize}
    $originalRestart = ${function:script:Restart-AapAoPostgresClients}
    $script:ExistingDbs = @('orchestrator', 'temporal', 'temporal_visibility')
    $script:Created = @()
    function script:Get-AapAoSetting { param($Name, $Default) return $Default }
    function script:Get-AapAoPostgresStorageClass { return 'topolvm-provisioner' }
    function script:Get-AapAoPostgresImage { return 'registry.redhat.io/rhel9/postgresql-15' }
    function script:Get-AapAoPostgresStorageSize { param($Namespace) return '3Gi' }
    function script:Restart-AapAoPostgresClients { param($Namespace) }
    function script:Invoke-AapKubectlNative {
      param([string[]]$Arguments, [switch]$AllowFailure)
      $line = $Arguments -join ' '
      if ($line -like 'apply -f *' -or $line -like 'rollout status *') {
        return [pscustomobject]@{ Success = $true; Stdout = ''; Stderr = '' }
      }
      if ($line -like 'get configmap orchestrator-postgres-ca-bundle *') {
        return [pscustomobject]@{ Success = $true; Stdout = 'CA-PEM'; Stderr = '' }
      }
      if ($line -like 'get secret orchestrator-postgres-ca *') {
        return [pscustomobject]@{ Success = $true; Stdout = ([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('CA-PEM'))); Stderr = '' }
      }
      if ($line -like 'exec * psql *') {
        $sql = $Arguments[-1]
        if ($sql -match "datname='([^']+)'") {
          $db = $Matches[1]
          $out = if ($script:ExistingDbs -contains $db) { '1' } else { '' }
          return [pscustomobject]@{ Success = $true; Stdout = $out; Stderr = '' }
        }
        if ($sql -match 'CREATE DATABASE "([^"]+)"') {
          $db = $Matches[1]
          $script:ExistingDbs += $db
          $script:Created += $db
          return [pscustomobject]@{ Success = $true; Stdout = ''; Stderr = '' }
        }
      }
      throw "Unexpected kubectl command: $line"
    }
    try {
      Ensure-AapAoPostgres -Namespace 'automation-orchestrator' 6>$null
      Ensure-AapAoPostgres -Namespace 'automation-orchestrator' 6>$null
      return $script:Created
    } finally {
      ${function:script:Invoke-AapKubectlNative} = $originalKubectl
      ${function:script:Get-AapAoSetting} = $originalSetting
      ${function:script:Get-AapAoPostgresStorageClass} = $originalClass
      ${function:script:Get-AapAoPostgresImage} = $originalImage
      ${function:script:Get-AapAoPostgresStorageSize} = $originalSize
      ${function:script:Restart-AapAoPostgresClients} = $originalRestart
    }
  }

  $createdList = @($dbCreateCalls)
  if ($createdList.Count -ne 1 -or $createdList[0] -ne 'execution_plane') {
    throw "Expected only execution_plane to be created once, got: $($createdList -join ', ')"
  }

  Write-Host 'AO PostgreSQL database and secret tests passed'
} finally {
  Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
}
