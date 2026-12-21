$Script:AapAoDatabaseSecrets = [ordered]@{
  'orchestrator-postgres-secret' = 'orchestrator' # pragma: allowlist secret
  'temporal-postgres-secret' = 'temporal' # pragma: allowlist secret
  'temporal-visibility-postgres-secret' = 'temporal_visibility' # pragma: allowlist secret
  # The operator looks up this Secret by default when the CR omits
  # spec.postgres.executionPlaneDatabase for compatibility with older CRDs.
  'automation-orchestrator-execution-plane-database' = 'execution_plane'
}

function Get-AapAoSetting {
  param(
    [Parameter(Mandatory)][string]$Name,
    [string]$Default = ''
  )

  $value = [Environment]::GetEnvironmentVariable($Name)
  if (-not $value) { $value = Get-AapConfigValue $Name }
  if (-not $value) { $value = $Default }
  return $value
}

function Get-AapAoManifestPath {
  param([Parameter(Mandatory)][string]$Name)
  return Join-Path $Script:AapDemoRepoRoot "addons/ao/manifests/$Name"
}

function New-AapAoManifestFile {
  param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][hashtable]$Replacements
  )
  return Write-AapNativeManifest -ManifestPath (Get-AapAoManifestPath -Name $Name) -Replacements $Replacements
}

function New-AapAoJsonFile {
  param([Parameter(Mandatory)]$Object)
  $path = Join-Path ([IO.Path]::GetTempPath()) ("aap-ao-{0}.json" -f ([guid]::NewGuid().ToString('N')))
  [IO.File]::WriteAllText($path, ($Object | ConvertTo-Json -Depth 20 -Compress), (New-Object Text.UTF8Encoding($false)))
  return $path
}

function Get-AapAoStorageClass {
  $explicit = Get-AapAoSetting -Name 'AO_STORAGE_CLASS'
  if ($explicit) { return $explicit }
  foreach ($candidate in @('nfs-local-rwx', 'topolvm-provisioner', 'crc-csi-hostpath-provisioner', 'standard')) {
    if ((Invoke-AapKubectlNative -Arguments @('get', 'sc', $candidate) -AllowFailure).Success) {
      return $candidate
    }
  }
  throw 'No suitable StorageClass found for Automation Orchestrator. Set AO_STORAGE_CLASS or run aap-demo create.'
}

function Invoke-AapAoSccGrant {
  param(
    [Parameter(Mandatory)][string]$Scc,
    [Parameter(Mandatory)][string]$ServiceAccount,
    [Parameter(Mandatory)][string]$Namespace
  )

  $oc = Get-AapNativeExecutable 'oc'
  $result = Invoke-AapNativeProcess -FilePath $oc -ArgumentList @(
    'adm', 'policy', 'add-scc-to-user', $Scc, "system:serviceaccount:$Namespace`:$ServiceAccount"
  )
  if (-not $result.Success) {
    throw "Failed to grant $Scc SCC to ${Namespace}/${ServiceAccount}: $($result.Stderr.Trim())"
  }
}

function Copy-AapAoPullSecret {
  param([Parameter(Mandatory)][string]$Namespace)

  $name = 'automation-orchestrator-pull-secret'
  $pullPath = Get-AapPullSecretPath
  if ($pullPath) {
    $generated = Invoke-AapKubectlNative -Arguments @(
      'create', 'secret', 'generic', $name, "--from-file=.dockerconfigjson=$pullPath",
      '--type=kubernetes.io/dockerconfigjson', '-n', $Namespace, '--dry-run=client', '-o', 'json'
    )
    $secret = $generated.Stdout | ConvertFrom-Json
  } else {
    $secret = Get-AapKubectlJson -Arguments @('get', 'secret', 'redhat-operators-pull-secret', '-n', $Script:AapDemoDefaultNamespace)
    if (-not $secret) {
      throw 'No pull secret found. Save one under ~/.aap-demo or deploy AAP first.'
    }
    $secret.metadata = @{ name = $name; namespace = $Namespace }
    $secret.PSObject.Properties.Remove('status')
    foreach ($field in @('resourceVersion', 'uid', 'creationTimestamp', 'managedFields', 'ownerReferences', 'annotations')) {
      $secret.metadata.PSObject.Properties.Remove($field)
    }
  }

  $secret.metadata.name = $name
  $secret.metadata.namespace = $Namespace
  $path = New-AapAoJsonFile -Object $secret
  try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $path) | Out-Null }
  finally { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
}

function Ensure-AapAoNamespace {
  param([Parameter(Mandatory)][string]$Namespace)

  if (-not (Invoke-AapKubectlNative -Arguments @('get', 'namespace', $Namespace) -AllowFailure).Success) {
    Invoke-AapKubectlNative -Arguments @('create', 'namespace', $Namespace) | Out-Null
  }
  foreach ($scc in @('anyuid', 'privileged')) {
    Invoke-AapAoSccGrant -Scc $scc -ServiceAccount 'default' -Namespace $Namespace
  }
  if (-not (Invoke-AapKubectlNative -Arguments @('get', 'serviceaccount', 'redhat-operators', '-n', $Namespace) -AllowFailure).Success) {
    Invoke-AapKubectlNative -Arguments @('create', 'serviceaccount', 'redhat-operators', '-n', $Namespace) | Out-Null
  }
  foreach ($scc in @('anyuid', 'privileged')) {
    Invoke-AapAoSccGrant -Scc $scc -ServiceAccount 'redhat-operators' -Namespace $Namespace
  }
}

function Ensure-AapAoCatalogSource {
  param([Parameter(Mandatory)][string]$Namespace)

  $sourceNamespace = Get-AapAoSetting -Name 'AO_CATALOG_NAMESPACE' -Default $Script:AapDemoDefaultNamespace
  $source = Get-AapKubectlJson -Arguments @('get', 'catalogsource', 'redhat-operators', '-n', $sourceNamespace)
  if (-not $source) { throw "AAP redhat-operators CatalogSource not found in $sourceNamespace" }

  $catalog = [ordered]@{
    apiVersion = 'operators.coreos.com/v1alpha1'
    kind = 'CatalogSource'
    metadata = @{ name = 'redhat-operators'; namespace = $Namespace }
    spec = [ordered]@{
      sourceType = 'grpc'
      address = "redhat-operators.$sourceNamespace.svc:50051"
      displayName = 'Red Hat Operators'
      publisher = 'Red Hat'
      updateStrategy = @{ registryPoll = @{ interval = '10m' } }
    }
  }
  $path = New-AapAoJsonFile -Object $catalog
  try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $path) | Out-Null }
  finally { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }

  $timeout = [int](Get-AapAoSetting -Name 'AO_CATALOG_TIMEOUT' -Default '600')
  for ($i = 0; $i -lt $timeout; $i += 5) {
    $current = Get-AapKubectlJson -Arguments @('get', 'catalogsource', 'redhat-operators', '-n', $Namespace)
    $status = if ($current -and $current.PSObject.Properties['status']) { $current.status } else { $null }
    $connectionState = if ($status -and $status.PSObject.Properties['connectionState']) { $status.connectionState } else { $null }
    if ($connectionState -and $connectionState.lastObservedState -eq 'READY') {
      if ((Invoke-AapKubectlNative -Arguments @('get', 'packagemanifest', 'automation-orchestrator-operator', '-n', $Namespace) -AllowFailure).Success) {
        return
      }
    }
    Start-Sleep -Seconds 5
  }
  throw "AO CatalogSource did not become READY in $Namespace"
}

function Get-AapAoPostgresStorageClass {
  # PostgreSQL wants block storage, not NFS: topolvm-provisioner, else the
  # cluster's default class unless that is the NFS one. Never AO's shared class.
  $explicit = Get-AapAoSetting -Name 'AO_POSTGRES_STORAGE_CLASS'
  if ($explicit) { return $explicit }
  if ((Invoke-AapKubectlNative -Arguments @('get', 'sc', 'topolvm-provisioner') -AllowFailure).Success) {
    return 'topolvm-provisioner'
  }
  $classes = Get-AapKubectlJson -Arguments @('get', 'sc')
  foreach ($class in @($classes.items)) {
    $annotations = $class.metadata.annotations
    if ($annotations -and $annotations.PSObject.Properties['storageclass.kubernetes.io/is-default-class'] -and
        $annotations.'storageclass.kubernetes.io/is-default-class' -eq 'true' -and
        $class.metadata.name -ne 'nfs-local-rwx') {
      return $class.metadata.name
    }
  }
  throw "No block StorageClass found for AO's PostgreSQL. Set AO_POSTGRES_STORAGE_CLASS to a ReadWriteOnce block StorageClass."
}

function Get-AapAoPostgresImage {
  # AAP's own PostgreSQL 15 image is already on the node (ADR-043).
  $explicit = Get-AapAoSetting -Name 'AO_POSTGRES_IMAGE'
  if ($explicit) { return $explicit }
  $sets = Get-AapKubectlJson -Arguments @('get', 'statefulset', '-n', $Script:AapDemoDefaultNamespace)
  foreach ($set in @($sets.items)) {
    foreach ($container in @($set.spec.template.spec.containers)) {
      if ($container.image -match '/rhel[0-9]+/postgresql-15[@:]') { return $container.image }
    }
  }
  return 'registry.redhat.io/rhel9/postgresql-15'
}

function Reset-AapAoPostgresStorage {
  # --force starts AO on an empty database, as the macOS and Linux installer does.
  param([Parameter(Mandatory)][string]$Namespace)
  Write-Host 'Resetting PostgreSQL for a fresh database...'
  Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'delete', 'statefulset', 'orchestrator-postgres', '-n', $Namespace, '--ignore-not-found', '--wait=true'
  ) | Out-Null
  Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'wait', '--for=delete', 'pod/orchestrator-postgres-0', '-n', $Namespace, '--timeout=180s'
  ) | Out-Null
  # Check what is left rather than the exit codes above: kubectl wait on a pod
  # that is already gone fails on some kubectl versions.
  foreach ($left in @('statefulset/orchestrator-postgres', 'pod/orchestrator-postgres-0')) {
    if (-not (Test-AapAoResourceAbsent -Namespace $Namespace -Resource $left)) {
      throw "$left is still present or could not be checked; refusing to delete its PVC"
    }
  }
  if (Test-AapAoResourceAbsent -Namespace $Namespace -Resource 'pvc/data-orchestrator-postgres-0') { return }
  Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'delete', 'pvc', 'data-orchestrator-postgres-0', '-n', $Namespace, '--wait=false'
  ) | Out-Null
  $gone = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'wait', '--for=delete', 'pvc/data-orchestrator-postgres-0', '-n', $Namespace, '--timeout=180s'
  )
  if (-not $gone.Success) { throw 'PostgreSQL PVC did not finish deleting; refusing to recreate AO' }
}

function Test-AapAoResourceAbsent {
  # True only when the API server answers that the resource does not exist.
  # Any other error (API unreachable, RBAC) counts as present.
  param([Parameter(Mandatory)][string]$Namespace, [Parameter(Mandatory)][string]$Resource)
  $result = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'get', $Resource, '-n', $Namespace, '--ignore-not-found', '-o', 'name'
  )
  return ($result.Success -and -not ([string]$result.Stdout).Trim())
}

function Get-AapAoSecretValue {
  param([Parameter(Mandatory)][string]$Namespace, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Key)
  $escaped = $Key.Replace('.', '\.')
  $result = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'get', 'secret', $Name, '-n', $Namespace, '-o', "jsonpath={.data.$escaped}"
  )
  if (-not ($result.Success -and $result.Stdout -and $result.Stdout.Trim())) { return $null }
  [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($result.Stdout.Trim()))
}

function Restart-AapAoPostgresClients {
  # AO's pods read the CA Secret only when they start. The operator does not
  # connect to PostgreSQL and is left running.
  param([Parameter(Mandatory)][string]$Namespace)
  $list = Invoke-AapKubectlNative -AllowFailure -Arguments @('get', 'deployment', '-n', $Namespace, '-o', 'name')
  # The CA Secret is already updated, so a later enable would not retry the restart.
  if (-not $list.Success) {
    throw "Could not list AO deployments to restart them for the renewed PostgreSQL CA; run: kubectl rollout restart deployment -n $Namespace"
  }
  foreach ($deployment in @($list.Stdout -split "`r?`n" | Where-Object { $_ })) {
    if ($deployment -like '*-operator-controller-manager') { continue }
    if ($deployment -notlike '*/automation-orchestrator-*') { continue }
    Invoke-AapKubectlNative -Arguments @('rollout', 'restart', $deployment, '-n', $Namespace) | Out-Null
  }
}

function Test-AapAoCnpgClusterPresent {
  param([Parameter(Mandatory)][string]$Namespace)
  $crd = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'get', 'crd', 'clusters.postgresql.cnpg.io', '--ignore-not-found', '-o', 'name'
  )
  if (-not $crd.Success) { throw 'Could not check for CloudNativePG; refusing to change AO PostgreSQL' }
  if (-not ([string]$crd.Stdout).Trim()) { return $false }
  $cluster = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'get', 'clusters.postgresql.cnpg.io', 'orchestrator-postgres', '-n', $Namespace, '--ignore-not-found', '-o', 'name'
  )
  if (-not $cluster.Success) { throw 'Could not check the CloudNativePG cluster; refusing to change AO PostgreSQL' }
  return [bool]([string]$cluster.Stdout).Trim()
}

function Remove-AapAoCnpgStorage {
  param([Parameter(Mandatory)][string]$Namespace)
  $deleted = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'delete', 'clusters.postgresql.cnpg.io', 'orchestrator-postgres', '-n', $Namespace,
    '--ignore-not-found', '--wait=true', '--timeout=180s'
  )
  if (-not $deleted.Success) { throw 'Could not delete the CloudNativePG cluster; refusing to replace PostgreSQL' }
  if (Test-AapAoCnpgClusterPresent -Namespace $Namespace) {
    throw 'CloudNativePG cluster still exists; refusing to replace PostgreSQL'
  }
  $crd = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'get', 'crd', 'databases.postgresql.cnpg.io', '--ignore-not-found', '-o', 'name'
  )
  if (-not $crd.Success) { throw 'Could not check CloudNativePG databases; refusing to replace PostgreSQL' }
  if (([string]$crd.Stdout).Trim()) {
    foreach ($database in @('orchestrator', 'temporal', 'temporal-visibility')) {
      $databaseCluster = Invoke-AapKubectlNative -AllowFailure -Arguments @(
        'get', 'database', $database, '-n', $Namespace, '--ignore-not-found', '-o', 'jsonpath={.spec.cluster.name}'
      )
      if (-not $databaseCluster.Success) {
        throw "Could not check CloudNativePG database $database; refusing to replace PostgreSQL"
      }
      $databaseClusterName = ([string]$databaseCluster.Stdout).Trim()
      if (-not $databaseClusterName) { continue }
      if ($databaseClusterName -ne 'orchestrator-postgres') {
        throw "CloudNativePG database $database belongs to $databaseClusterName; refusing to replace PostgreSQL"
      }
      $databaseDelete = Invoke-AapKubectlNative -AllowFailure -Arguments @(
        'delete', 'database', $database, '-n', $Namespace, '--wait=true', '--timeout=180s'
      )
      if (-not $databaseDelete.Success) {
        throw "Could not delete CloudNativePG database $database; refusing to replace PostgreSQL"
      }
    }
  }
  $pvc = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'delete', 'pvc', 'orchestrator-postgres-1', '-n', $Namespace,
    '--ignore-not-found', '--wait=true', '--timeout=180s'
  )
  if (-not $pvc.Success) { throw 'Could not delete the CloudNativePG PVC; refusing to replace PostgreSQL' }
}

function Assert-AapAoPostgresStorageSize {
  param([Parameter(Mandatory)][string]$Size)
  if ($Size -cnotmatch '\A[0-9]+([.][0-9]+)?([EPTGMK]i|[EPTGMkmun]|[eE][+-]?[0-9]+)?\z' -or
      $Size -cmatch '\A0+([.]0+)?([EPTGMK]i|[EPTGMkmun]|[eE][+-]?[0-9]+)?\z') {
    throw "PostgreSQL storage size '$Size' is not a supported Kubernetes quantity"
  }
}

function Get-AapAoPostgresStorageSize {
  param([Parameter(Mandatory)][string]$Namespace)

  $requested = Get-AapAoSetting -Name 'AO_STORAGE_SIZE' -Default '3Gi'
  $size = $null
  $set = Invoke-AapKubectlNative -AllowFailure -Arguments @(
    'get', 'statefulset', 'orchestrator-postgres', '-n', $Namespace, '--ignore-not-found', '-o', 'json'
  )
  if (-not $set.Success) { throw 'Could not read the PostgreSQL StatefulSet; refusing to apply the manifest' }
  if (([string]$set.Stdout).Trim()) {
    try { $object = $set.Stdout | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'Could not parse the PostgreSQL StatefulSet; refusing to apply the manifest' }
    $claims = @($object.spec.volumeClaimTemplates | Where-Object { $_.metadata.name -eq 'data' })
    if ($claims.Count -ne 1 -or -not $claims[0].spec.resources.requests.storage) {
      throw 'Could not read the PostgreSQL StatefulSet claim size; refusing to apply the manifest'
    }
    $size = [string]$claims[0].spec.resources.requests.storage
  } else {
    $pvc = Invoke-AapKubectlNative -AllowFailure -Arguments @(
      'get', 'pvc', 'data-orchestrator-postgres-0', '-n', $Namespace, '--ignore-not-found', '-o', 'json'
    )
    if (-not $pvc.Success) { throw 'Could not read the retained PostgreSQL PVC; refusing to apply the manifest' }
    if (([string]$pvc.Stdout).Trim()) {
      try { $object = $pvc.Stdout | ConvertFrom-Json -ErrorAction Stop }
      catch { throw 'Could not parse the retained PostgreSQL PVC; refusing to apply the manifest' }
      $size = [string]$object.spec.resources.requests.storage
      if (-not $size) { throw 'Could not read the retained PostgreSQL PVC size; refusing to apply the manifest' }
    }
  }
  if (-not $size) { $size = $requested }
  Assert-AapAoPostgresStorageSize -Size $size
  if ($size -ne $requested) { Write-Host "  Preserving PostgreSQL claim size in manifest: $size (requested: $requested)" }
  return $size
}

function Ensure-AapAoPostgres {
  param([Parameter(Mandatory)][string]$Namespace, [switch]$Reset)

  if ($Reset) {
    Assert-AapAoPostgresStorageSize -Size (Get-AapAoSetting -Name 'AO_STORAGE_SIZE' -Default '3Gi')
    Reset-AapAoPostgresStorage -Namespace $Namespace
  }

  # Both values go into the YAML, so allow only image and name characters.
  $image = Get-AapAoPostgresImage
  if ($image -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9._/:@-]*\z') { throw "PostgreSQL image '$image' is not a valid image reference" }
  $storageClass = Get-AapAoPostgresStorageClass
  if ($storageClass -cnotmatch '\A[a-z0-9]([a-z0-9.-]*[a-z0-9])?\z') { throw "StorageClass '$storageClass' is not a valid name" }
  $storageSize = Get-AapAoPostgresStorageSize -Namespace $Namespace
  $postgres = New-AapAoManifestFile -Name 'postgres.yaml' -Replacements @{
    '__NAMESPACE__' = $Namespace
    '__STORAGE_CLASS__' = $storageClass
    '__STORAGE_SIZE__' = $storageSize
    '__POSTGRES_IMAGE__' = $image
  }
  try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $postgres) | Out-Null }
  finally { Remove-Item -LiteralPath $postgres -Force -ErrorAction SilentlyContinue }

  # The CR's caCertSecretRef names orchestrator-postgres-ca. service-ca signs the
  # server certificate and publishes its CA in the -ca-bundle ConfigMap.
  $ca = $null
  for ($i = 0; $i -lt 120; $i += 2) {
    $result = Invoke-AapKubectlNative -AllowFailure -Arguments @(
      'get', 'configmap', 'orchestrator-postgres-ca-bundle', '-n', $Namespace, '-o', 'jsonpath={.data.service-ca\.crt}'
    )
    if ($result.Success -and $result.Stdout -and $result.Stdout.Trim()) { $ca = $result.Stdout; break }
    Start-Sleep -Seconds 2
  }
  if (-not $ca) { throw 'service-ca did not issue the PostgreSQL certificate within 2 minutes' }
  # Each enable copies the CA again. When service-ca has rotated it, AO's
  # running pods still trust the old one until they restart.
  $previous = Get-AapAoSecretValue -Namespace $Namespace -Name 'orchestrator-postgres-ca' -Key 'ca.crt'
  $rotated = $previous -and ($previous.TrimEnd() -ne $ca.TrimEnd())
  $manifest = [ordered]@{
    apiVersion = 'v1'; kind = 'Secret'; metadata = @{ name = 'orchestrator-postgres-ca'; namespace = $Namespace }
    type = 'Opaque'; stringData = @{ 'ca.crt' = $ca }
  }
  $path = New-AapAoJsonFile -Object $manifest
  try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $path) | Out-Null }
  finally { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
  if ($rotated) {
    Write-AapStep 'PostgreSQL CA renewed by service-ca; restarting AO to trust it'
    Restart-AapAoPostgresClients -Namespace $Namespace
  }

  Invoke-AapKubectlNative -Arguments @('rollout', 'status', 'statefulset/orchestrator-postgres', '-n', $Namespace, '--timeout=600s') | Out-Null
  foreach ($database in $Script:AapAoDatabaseSecrets.Values) {
    $exists = Invoke-AapKubectlNative -AllowFailure -Arguments @(
      'exec', '-n', $Namespace, 'orchestrator-postgres-0', '--', 'psql', '-U', 'postgres', '-tAc',
      "SELECT 1 FROM pg_database WHERE datname='$database'"
    )
    if (-not ($exists.Success -and $exists.Stdout -and $exists.Stdout.Trim() -eq '1')) {
      Invoke-AapKubectlNative -Arguments @(
        'exec', '-n', $Namespace, 'orchestrator-postgres-0', '--', 'psql', '-U', 'postgres', '-c',
        "CREATE DATABASE `"$database`" OWNER orchestrator"
      ) | Out-Null
      $verified = Invoke-AapKubectlNative -AllowFailure -Arguments @(
        'exec', '-n', $Namespace, 'orchestrator-postgres-0', '--', 'psql', '-U', 'postgres', '-tAc',
        "SELECT 1 FROM pg_database WHERE datname='$database'"
      )
      if (-not ($verified.Success -and $verified.Stdout -and $verified.Stdout.Trim() -eq '1')) {
        throw "PostgreSQL database $database was not created"
      }
    }
  }
}

function Wait-AapAoOperator {
  param([Parameter(Mandatory)][string]$Namespace)

  $timeout = [int](Get-AapAoSetting -Name 'AO_OPERATOR_TIMEOUT' -Default '900')
  for ($i = 0; $i -lt $timeout; $i += 5) {
    $plans = Get-AapKubectlJson -Arguments @('get', 'installplan', '-n', $Namespace)
    foreach ($plan in @($plans.items)) {
      $planStatus = if ($plan -and $plan.PSObject.Properties['status']) { $plan.status } else { $null }
      $planPhase = if ($planStatus -and $planStatus.PSObject.Properties['phase']) { $planStatus.phase } else { $null }
      if (-not $plan.spec.approved -and $planPhase -ne 'Failed') {
        $approve = '{"spec":{"approved":true}}'
        Invoke-AapKubectlNative -Arguments @('patch', 'installplan', $plan.metadata.name, '-n', $Namespace, '--type=merge', '-p', $approve) | Out-Null
      }
    }

    $csvs = Get-AapKubectlJson -Arguments @('get', 'csv', '-n', $Namespace)
    $csv = @($csvs.items) | Where-Object { $_.metadata.name -match 'automation-orchestrator' } | Select-Object -First 1
    $csvStatus = if ($csv -and $csv.PSObject.Properties['status']) { $csv.status } else { $null }
    if ($csvStatus -and $csvStatus.phase -eq 'Succeeded') {
      if ((Invoke-AapKubectlNative -Arguments @('wait', '--for=condition=Available', 'deployment/automation-orchestrator-operator-controller-manager', '-n', $Namespace, '--timeout=5s') -AllowFailure).Success) {
        return
      }
    }
    Start-Sleep -Seconds 5
  }
  throw 'Automation Orchestrator operator did not become ready before the timeout'
}

function Get-AapAoStatePath { Join-Path $Script:AapDemoConfigDir 'ao-native-state.json' }

function Get-AapAoState {
  $path = Get-AapAoStatePath
  if (Test-Path -LiteralPath $path) { return Get-Content -LiteralPath $path -Raw | ConvertFrom-Json }
  return [pscustomobject]@{}
}

function Save-AapAoState {
  param([Parameter(Mandatory)]$State)
  $path = Get-AapAoStatePath
  $dir = Split-Path -Parent $path
  if ($dir -and -not (Test-Path -LiteralPath $dir)) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
  }
  Set-AapUtf8Content -Path $path -Value ($State | ConvertTo-Json -Depth 10)
}

function Ensure-AapAoDatabaseSecrets {
  param(
    [Parameter(Mandatory)][string]$Namespace,
    [switch]$Reset
  )

  $state = Get-AapAoState
  $postgresPassword = Get-AapAoSecretValue -Namespace $Namespace -Name 'orchestrator-postgres-secret' -Key 'password'
  if (-not $postgresPassword -and $state.PSObject.Properties['PostgresPassword']) {
    $postgresPassword = $state.PostgresPassword
  }
  if (-not $postgresPassword) {
    if (-not $Reset -and -not (Test-AapAoResourceAbsent -Namespace $Namespace -Resource 'pvc/data-orchestrator-postgres-0')) {
      throw "AO's PostgreSQL data was kept but its password Secret is missing. Restore orchestrator-postgres-secret, or run aap-demo enable ao --force to reset AO's data."
    }
    $postgresPassword = [guid]::NewGuid().ToString('N')
  }
  $state | Add-Member -NotePropertyName PostgresPassword -NotePropertyValue $postgresPassword -Force

  $adminPassword = Get-AapAoSecretValue -Namespace $Namespace -Name 'automation-orchestrator-initial-admin-password' -Key 'password'
  if (-not $adminPassword -and $state.PSObject.Properties['AdminPassword']) {
    $adminPassword = $state.AdminPassword
  }
  if (-not $adminPassword) {
    $adminPassword = [guid]::NewGuid().ToString('N')
  }
  $state | Add-Member -NotePropertyName AdminPassword -NotePropertyValue $adminPassword -Force
  Save-AapAoState -State $state

  $secrets = @(
    foreach ($entry in $Script:AapAoDatabaseSecrets.GetEnumerator()) {
      @{
        Name = $entry.Key
        Data = @{ database = $entry.Value; host = 'orchestrator-postgres-rw'; password = $postgresPassword; port = '5432'; username = 'orchestrator' }
        Type = 'kubernetes.io/basic-auth'
      }
    }
    @{ Name = 'automation-orchestrator-initial-admin-password'; Data = @{ password = $adminPassword }; Type = 'Opaque' }
  )
  foreach ($item in $secrets) {
    $manifest = [ordered]@{
      apiVersion = 'v1'; kind = 'Secret'; metadata = @{ name = $item.Name; namespace = $Namespace }
      type = $item.Type; stringData = $item.Data
    }
    $path = New-AapAoJsonFile -Object $manifest
    try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $path) | Out-Null }
    finally { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
  }
}

function Wait-AapAoResource {
  param([Parameter(Mandatory)][string]$Namespace)
  $timeout = [int](Get-AapAoSetting -Name 'AO_INSTANCE_TIMEOUT' -Default '1200')
  for ($i = 0; $i -lt $timeout; $i += 10) {
    $instance = Get-AapKubectlJson -Arguments @('get', 'automationorchestrator', 'automation-orchestrator', '-n', $Namespace)
  $conditions = if ($instance -and $instance.PSObject.Properties['status'] -and $instance.status.PSObject.Properties['conditions']) {
    @($instance.status.conditions)
  } else {
    @()
  }
  $ready = @($conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' })
  $degraded = @($conditions | Where-Object { $_.type -eq 'Degraded' -and $_.status -eq 'True' })
    $route = Invoke-AapKubectlNative -Arguments @('get', 'route', 'automation-orchestrator', '-n', $Namespace, '-o', 'jsonpath={.spec.host}') -AllowFailure
    if ($ready.Count -gt 0 -and $degraded.Count -eq 0 -and $route.Success -and $route.Stdout.Trim()) { return $route.Stdout.Trim() }
    Start-Sleep -Seconds 10
  }
  throw 'Automation Orchestrator did not become Ready before the timeout'
}

function ConvertTo-AapAoHostListJson {
  param([Parameter(Mandatory)][string[]]$Hosts)
  return (ConvertTo-Json -InputObject @($Hosts) -Compress)
}

# AO's ollama provider is Ollama on the host (ADR-046), reached through CRC.
$Script:AapAoHostOllamaUrl = 'http://192.168.127.254:11434/v1'

function Get-AapAoLlmProvider {
  $provider = $env:AO_LLM_PROVIDER
  if (-not $provider) { $provider = Get-AapConfigValue 'AO_LLM_PROVIDER' }
  if (-not $provider) { $provider = 'ollama' }
  return $provider
}

function Get-AapAoOllamaBaseUrl {
  # AO_LLM_BASE_URL overrides the host URL for this run. A value that only
  # matches the saved one belongs to the external provider and is ignored.
  $url = $env:AO_LLM_BASE_URL
  if (-not $url -or $url -eq (Get-AapConfigValue 'AO_LLM_BASE_URL')) { $url = $Script:AapAoHostOllamaUrl }
  return $url
}

function Get-AapAoOllamaModel {
  $model = $env:OLLAMA_MODEL
  if (-not $model) { $model = Get-AapConfigValue 'OLLAMA_MODEL' }
  return $model
}

function Set-AapAoLocalAccess {
  param([Parameter(Mandatory)][string]$Namespace)

  $aapRoute = Invoke-AapKubectlNative -Arguments @('get', 'route', 'aap', '-n', $Script:AapDemoDefaultNamespace, '-o', 'jsonpath={.spec.host}') -AllowFailure
  if (-not $aapRoute.Success -or -not $aapRoute.Stdout.Trim()) { return }
  $aapHost = $aapRoute.Stdout.Trim()
  $router = Invoke-AapKubectlNative -Arguments @('get', 'svc', 'router-internal-default', '-n', 'openshift-ingress', '-o', 'jsonpath={.spec.clusterIP}') -AllowFailure
  if (-not $router.Success -or -not $router.Stdout.Trim()) { return }

  $aoRoute = Invoke-AapKubectlNative -Arguments @('get', 'route', 'automation-orchestrator', '-n', $Namespace, '-o', 'jsonpath={.spec.host}') -AllowFailure
  $hosts = @($aapHost)
  if ($aoRoute.Success -and $aoRoute.Stdout.Trim()) { $hosts += $aoRoute.Stdout.Trim() }
  $aliasPatch = @{ spec = @{ template = @{ spec = @{ hostAliases = @(@{ ip = $router.Stdout.Trim(); hostnames = $hosts }) } } } } | ConvertTo-Json -Depth 8 -Compress
  foreach ($deployment in @('automation-orchestrator-backend', 'automation-orchestrator-worker', 'automation-orchestrator-background-worker')) {
    if ((Invoke-AapKubectlNative -Arguments @('get', 'deployment', $deployment, '-n', $Namespace) -AllowFailure).Success) {
      Invoke-AapKubectlNative -Arguments @('patch', 'deployment', $deployment, '-n', $Namespace, '--type=merge', '-p', $aliasPatch) | Out-Null
    }
  }

  $allowed = @($aapHost)
  if ((Get-AapAoLlmProvider) -eq 'ollama') {
    $llmHost = ([uri](Get-AapAoOllamaBaseUrl)).Host
    if ($llmHost) { $allowed += $llmHost }
  }
  $allowedHostsJson = ConvertTo-AapAoHostListJson -Hosts $allowed
  $config = [ordered]@{
    apiVersion = 'v1'; kind = 'ConfigMap'
    metadata = @{ name = 'automation-orchestrator-admin-settings'; namespace = $Namespace; labels = @{ 'app.kubernetes.io/managed-by' = 'aap-demo'; 'app.kubernetes.io/part-of' = 'automation-orchestrator' } }
    data = @{ APP_INTEGRATION_URL_ALLOWED_HOSTS = $allowedHostsJson; APP_WORKFLOW_HTTP_REQUEST_ALLOWED_HOSTS = $allowedHostsJson }
  }
  $path = New-AapAoJsonFile -Object $config
  try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $path) | Out-Null }
  finally { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
  $crPatch = @{ spec = @{ workflowHttpRequestAllowedHosts = @($aapHost) } } | ConvertTo-Json -Depth 6 -Compress
  Invoke-AapKubectlNative -Arguments @('patch', 'automationorchestrator', 'automation-orchestrator', '-n', $Namespace, '--type=merge', '-p', $crPatch) -AllowFailure | Out-Null
}

function Test-AapAoForce {
  param([string[]]$ScriptArgs = @(), [string]$Setting = '')
  return (($ScriptArgs -contains '--force') -or ($Setting.Trim() -in @('1', 'true', 'yes', 'on')))
}

function Invoke-AapAoAddonNative {
  param(
    [string[]]$ScriptArgs = @(),
    [string]$Namespace = 'automation-orchestrator'
  )

  $action = if ($ScriptArgs.Count -gt 0) { $ScriptArgs[0].ToLowerInvariant() } else { 'deploy' }
  if ($action -in @('--delete', 'delete')) {
    Write-Host 'Removing Automation Orchestrator...'
    Invoke-AapKubectlNative -Arguments @('delete', 'automationorchestrator', '--all', '-n', $Namespace, '--wait=false') -AllowFailure | Out-Null
    Invoke-AapKubectlNative -Arguments @('delete', 'subscription', 'automation-orchestrator-operator', '-n', $Namespace, '--wait=false') -AllowFailure | Out-Null
    Invoke-AapKubectlNative -Arguments @('delete', 'operatorgroup', 'automation-orchestrator-operator', '-n', $Namespace, '--wait=false') -AllowFailure | Out-Null
    Invoke-AapKubectlNative -Arguments @('delete', 'clusterrolebinding', 'automation-orchestrator-operator-cluster-rolebinding', '--ignore-not-found') -AllowFailure | Out-Null
    Invoke-AapKubectlNative -Arguments @('delete', 'clusterrole', 'automation-orchestrator-operator-cluster-role', '--ignore-not-found') -AllowFailure | Out-Null
    Invoke-AapKubectlNative -Arguments @('delete', 'namespace', $Namespace, '--ignore-not-found', '--wait=false') -AllowFailure | Out-Null
    if ($ScriptArgs -contains '--purge-data') { Remove-Item -LiteralPath (Get-AapAoStatePath) -Force -ErrorAction SilentlyContinue }
    Write-AapStep 'Automation Orchestrator removal requested'
    return
  }

  if (-not (Invoke-AapKubectlNative -Arguments @('get', 'ansiblemcpserver', 'aap-mcp-server', '-n', $Script:AapDemoDefaultNamespace) -AllowFailure).Success) {
    Write-AapStep 'AO requires mcp-server; deploy it first with aap-demo enable mcp-server'
    throw 'AO dependency mcp-server is not deployed'
  }

  # An install from before ADR-043 keeps AO's database in CloudNativePG. Stop
  # before any change unless a forced reinstall was asked for.
  $force = Test-AapAoForce -ScriptArgs $ScriptArgs -Setting (Get-AapAoSetting -Name 'FORCE')
  if ($force) { Assert-AapAoPostgresStorageSize -Size (Get-AapAoSetting -Name 'AO_STORAGE_SIZE' -Default '3Gi') }
  $cnpg = Test-AapAoCnpgClusterPresent -Namespace $Namespace
  if ($cnpg) {
    if (-not $force) {
      # As on macOS and Linux, a running CNPG-backed AO is left alone, with a note.
      $instance = Get-AapKubectlJson -Arguments @('get', 'automationorchestrator', 'automation-orchestrator', '-n', $Namespace)
      $conditions = if ($instance -and $instance.PSObject.Properties['status'] -and $instance.status.PSObject.Properties['conditions']) {
        @($instance.status.conditions)
      } else {
        @()
      }
      $ready = @($conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' })
      if ($ready.Count -gt 0) {
        Write-AapStep 'Automation Orchestrator already running'
        Write-Host "  Its database is still in CloudNativePG, which aap-demo no longer uses."
        Write-Host "  aap-demo enable ao --force moves AO to the new PostgreSQL and deletes AO's data."
        Set-AapAoLocalAccess -Namespace $Namespace
        return
      }
      Write-AapStep "This AO keeps its database in CloudNativePG, which aap-demo no longer uses"
      throw "Run aap-demo enable ao --force to move it to the new PostgreSQL. That deletes AO's data."
    }
    Write-Host 'Removing the CloudNativePG database from an older AO install...'
    Remove-AapAoCnpgStorage -Namespace $Namespace
  }

  Write-Host 'Deploying Automation Orchestrator natively...'
  Ensure-AapAoNamespace -Namespace $Namespace
  Copy-AapAoPullSecret -Namespace $Namespace
  Ensure-AapAoCatalogSource -Namespace $Namespace
  Ensure-AapAoDatabaseSecrets -Namespace $Namespace -Reset:$force

  $channel = Get-AapAoSetting -Name 'AO_OPERATOR_CHANNEL' -Default 'stable'
  $operatorSub = New-AapAoManifestFile -Name 'operator-subscription.yaml' -Replacements @{
    '__NAMESPACE__' = $Namespace; '__CATALOG_NAMESPACE__' = $Namespace; '__OPERATOR_CHANNEL__' = $channel
  }
  $operatorRbac = New-AapAoManifestFile -Name 'operator-rbac.yaml' -Replacements @{ '__NAMESPACE__' = $Namespace }
  try {
    Invoke-AapKubectlNative -Arguments @('apply', '-f', $operatorSub) | Out-Null
    Invoke-AapKubectlNative -Arguments @('apply', '-f', $operatorRbac) | Out-Null
  } finally {
    Remove-Item -LiteralPath $operatorSub, $operatorRbac -Force -ErrorAction SilentlyContinue
  }
  Wait-AapAoOperator -Namespace $Namespace

  Ensure-AapAoPostgres -Namespace $Namespace -Reset:$force

  $replicas = Get-AapAoSetting -Name 'AO_REPLICA_COUNT' -Default '1'
  $domain = Get-AapClusterAppsDomain -Namespace $Script:AapDemoDefaultNamespace
  $cr = New-AapAoManifestFile -Name 'automationorchestrator-cr.yaml' -Replacements @{
    '__NAMESPACE__' = $Namespace; '__INGRESS_HOST__' = "automation-orchestrator.$domain"
    '__PULL_SECRET_NAME__' = 'automation-orchestrator-pull-secret'; '__AO_REPLICA_COUNT__' = $replicas
  }
  try { Invoke-AapKubectlNative -Arguments @('apply', '-f', $cr) | Out-Null }
  finally { Remove-Item -LiteralPath $cr -Force -ErrorAction SilentlyContinue }

  $route = Wait-AapAoResource -Namespace $Namespace
  Set-AapAoLocalAccess -Namespace $Namespace
  Write-AapStep 'Automation Orchestrator deployed'
  Write-Host "  Route: https://$route"
  $state = Get-AapAoState
  if ($state.AdminPassword) { Write-Host "  Admin password: $($state.AdminPassword)" }
}
