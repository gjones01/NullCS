param(
  [string]$RepoRoot = "",
  [string]$OutRoot = "",
  [string]$PythonExe = $env:NULLCS_RELEASE_PYTHON,
  [switch]$SkipSidecarBuild,
  [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"

if ($PythonExe -and -not $SkipSidecarBuild -and -not $VerifyOnly) {
  & $PythonExe (Join-Path $PSScriptRoot 'verify-release-runtime.py')
  if ($LASTEXITCODE -ne 0) { throw 'Selected release Python does not match the validated dependency lock.' }
}

if (-not $RepoRoot) {
  $RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..\..\..")
}
if (-not $OutRoot) {
  $OutRoot = Join-Path $PSScriptRoot "..\src-tauri\resources\nullcs-backend"
}

$RepoRoot = (Resolve-Path $RepoRoot).Path
$OutRoot = [System.IO.Path]::GetFullPath($OutRoot)
$AllowedBase = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\src-tauri\resources"))
if (-not $OutRoot.StartsWith($AllowedBase.TrimEnd("\") + "\", [System.StringComparison]::OrdinalIgnoreCase)) {
  throw "Refusing to prepare backend outside src-tauri resources: $OutRoot"
}

# Release the verified canonical bundle only, not experimental model variants.
$modelFiles = @(
  "xgb_player_level_cs2cd.json", "xgb_player_level_cs2cd_features.txt",
  "xgb_player_level_cs2cd_training_manifest.json", "xgb_player_level_cs2cd_calibration.pkl",
  "encounter_nn_cs2cd.pt", "encounter_nn_cs2cd_features.json",
  "encounter_nn_cs2cd_preproc.pkl", "encounter_nn_cs2cd_training_manifest.json"
)
$trainingManifest = Get-Content -Raw -LiteralPath (Join-Path $RepoRoot 'main\data\processed\models\xgb_player_level_cs2cd_training_manifest.json') | ConvertFrom-Json
if ($trainingManifest.aggregate_summary.filters.feature_contract_version -eq 2) {
  # A bundle can match the source directory and still mix incompatible training artifacts.
  $modelRoot = Join-Path $RepoRoot 'main\data\processed\models'
  $nn = Get-Content -Raw -LiteralPath (Join-Path $modelRoot 'encounter_nn_cs2cd_training_manifest.json') | ConvertFrom-Json
  $cal = Get-Content -Raw -LiteralPath (Join-Path $modelRoot 'xgb_player_level_cs2cd_calibration_summary.json') | ConvertFrom-Json
  $digests = @{
    'encounter_nn_cs2cd_training_manifest.json' = $trainingManifest.aggregate_summary.encounter_manifest_sha256
    'encounter_nn_cs2cd.pt' = $nn.artifacts_sha256.model
    'encounter_nn_cs2cd_features.json' = $nn.artifacts_sha256.features
    'encounter_nn_cs2cd_preproc.pkl' = $nn.artifacts_sha256.preproc
    'xgb_player_level_cs2cd.json' = $trainingManifest.model_sha256
    'xgb_player_level_cs2cd_features.txt' = $trainingManifest.feature_list_sha256
    'xgb_player_level_cs2cd_calibration.pkl' = $cal.calibration_sha256
  }
  foreach ($name in $digests.Keys) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $modelRoot $name)).Hash -ne $digests[$name]) {
      throw "Model artifact does not match training metadata: $name"
    }
  }
  if ($cal.model_sha256 -ne $trainingManifest.model_sha256 -or
      $cal.feature_list_sha256 -ne $trainingManifest.feature_list_sha256 -or
      $cal.table_sha256 -ne $trainingManifest.table_sha256 -or $cal.stack_evaluation -ne 'nested') {
    throw 'Calibration metadata does not match the nested training run.'
  }
  $modelFiles += "xgb_player_level_cs2cd_calibration_summary.json"
}
if ($trainingManifest.pipeline_semantics -eq "corrected-v2") {
  $modelFiles += "xgb_player_level_cs2cd_pipeline_contract.json"
}
# Use the same inventory when copying and checking, including new source files.
$inputs = @(
  foreach ($tree in @('main\ui\api', 'main\src')) {
    Get-ChildItem -LiteralPath (Join-Path $RepoRoot $tree) -Recurse -Force -File |
      Where-Object {
        $_.FullName -notmatch '\\(__pycache__|state)\\' -and
        $_.Name -notmatch '^(AGENTS\.md|CODEBASE_RECOVERY_CONTEXT\.md|TRAINING_PROVENANCE_REPORT\.md|TRAINING_REPORT\.md|\.env.*)$|handoff|alpha_plan' -and
        $_.Extension -notin @('.pem', '.key', '.pfx', '.p12', '.pyc')
      } | ForEach-Object { $_.FullName.Substring($RepoRoot.Length + 1) }
  }
  'main\scripts\run_infer_pipeline.py'
  'main\scripts\explain_demo.py'
  'main\data\processed\player_features_cs2cd_shrinkage.json'
  foreach ($model in $modelFiles) { "main\data\processed\models\$model" }
)

function Assert-Bundle {
  $manifest = Get-Content -Raw -LiteralPath (Join-Path $OutRoot 'backend_manifest.json') | ConvertFrom-Json
  $hashes = @{}
  foreach ($file in $manifest.files) { $hashes[$file.path] = $file.sha256 }
  $required = @($inputs) + @('.nullcs-backend-root')
  if (-not $SkipSidecarBuild) { $required += 'nullcs-backend.exe' }
  if ($required.Count -ne $manifest.files.Count) { throw 'Backend file inventory changed. Rebuild the desktop backend.' }
  foreach ($relative in $required) {
    $key = $relative.Replace('\', '/')
    $stored = $hashes[$key]
    if (-not $stored -or (Get-FileHash -LiteralPath (Join-Path $OutRoot $relative)).Hash -ne $stored) {
      throw "Missing or changed backend payload: $relative"
    }
    if ($relative.StartsWith('main\') -and (Get-FileHash -LiteralPath (Join-Path $RepoRoot $relative)).Hash -ne $stored) {
      throw "Stale desktop backend source: $relative"
    }
  }
  Write-Host "[OK] verified $($inputs.Count) copied files against their sources and manifest"
}

if ($VerifyOnly) { Assert-Bundle; return }
if (Test-Path $OutRoot) {
  Remove-Item -LiteralPath $OutRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $OutRoot | Out-Null
Set-Content -LiteralPath (Join-Path $OutRoot ".nullcs-backend-root") -Value "NullCS packaged backend payload" -Encoding ASCII
foreach ($relative in $inputs) {
  $target = Join-Path $OutRoot $relative
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
  Copy-Item -LiteralPath (Join-Path $RepoRoot $relative) -Destination $target
}

if (-not $SkipSidecarBuild) {
  if (-not $PythonExe) {
    $candidate = Join-Path $RepoRoot "NewAnubisTri\.venv\Scripts\python.exe"
    $PythonExe = if (Test-Path $candidate) { $candidate } else { "python" }
  }
  $parser = & $PythonExe -c "from importlib.metadata import version; print(version('demoparser2'))"
  $pin = Get-Content (Join-Path $PSScriptRoot 'requirements-desktop.lock.txt') | Where-Object { $_ -match '^demoparser2==' }
  if ($LASTEXITCODE -ne 0 -or $pin -ne "demoparser2==$parser") { throw "Desktop parser differs from lock ($parser)" }
  $probe = & $PythonExe -m PyInstaller --version 2>$null
  if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed for $PythonExe. Install it in the backend environment or run with -SkipSidecarBuild for source-resource packaging only."
  }
  $workPath = Join-Path $PSScriptRoot "..\src-tauri\target\pyinstaller-work"
  $specPath = Join-Path $PSScriptRoot "..\src-tauri\target\pyinstaller-spec"
  New-Item -ItemType Directory -Force -Path $workPath, $specPath | Out-Null
  & $PythonExe -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --name nullcs-backend `
    --distpath $OutRoot `
    --workpath $workPath `
    --specpath $specPath `
    --paths (Join-Path $RepoRoot "main") `
    --collect-submodules main `
    --collect-submodules src `
    --collect-submodules demoparser2 `
    --copy-metadata demoparser2 `
    --copy-metadata xgboost `
    --copy-metadata pandas `
    --collect-submodules sklearn `
    --collect-submodules scipy._external.array_api_compat `
    --collect-submodules torch `
    --collect-submodules uvicorn `
    --collect-submodules fastapi `
    --additional-hooks-dir (Join-Path $PSScriptRoot "pyinstaller-hooks") `
    --hidden-import uvicorn.protocols.http.h11_impl `
    --hidden-import uvicorn.lifespan.on `
    --hidden-import multipart `
    --hidden-import python_multipart `
    (Join-Path $RepoRoot "main\ui\api\desktop_sidecar.py")
  if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed to build nullcs-backend.exe"
  }
}

if (-not $SkipSidecarBuild) {
  $runtime = & (Join-Path $OutRoot "nullcs-backend.exe") check-runtime
  Write-Host $runtime
  if ($LASTEXITCODE -ne 0 -or "$runtime" -notlike "*demoparser2 $parser)*") { throw "Packaged inference dependencies failed their runtime check." }
  & $PythonExe (Join-Path $PSScriptRoot 'collect-release-notices.py')
  if ($LASTEXITCODE -ne 0) { throw 'Release license collection failed.' }
}



# Authenticode must cover the executable that is actually launched, before hashing.
if ($env:NULLCS_WINDOWS_CERT_THUMBPRINT -and -not $SkipSidecarBuild) {
  $signTool = Get-Command signtool.exe -ErrorAction SilentlyContinue
  if (-not $signTool) { throw 'Put the Windows SDK signtool.exe on PATH before a signed release build.' }
  if (-not $env:NULLCS_WINDOWS_TIMESTAMP_URL) { throw 'A timestamp service is required for release signing.' }
  $sidecarPath = Join-Path $OutRoot 'nullcs-backend.exe'
  & $signTool.Source sign /sha1 $env:NULLCS_WINDOWS_CERT_THUMBPRINT /fd SHA256 /tr $env:NULLCS_WINDOWS_TIMESTAMP_URL /td SHA256 $sidecarPath
  if ($LASTEXITCODE -ne 0) { throw 'Sidecar signing failed.' }
  $signedSidecar = Get-AuthenticodeSignature -LiteralPath $sidecarPath
  if ($signedSidecar.Status -ne 'Valid' -or $signedSidecar.SignerCertificate.Thumbprint -ne $env:NULLCS_WINDOWS_CERT_THUMBPRINT -or -not $signedSidecar.TimeStamperCertificate) {
    throw 'Sidecar signature or timestamp verification failed.'
  }
}

$manifestFiles = Get-ChildItem -LiteralPath $OutRoot -Recurse -File |
  Where-Object { $_.Name -ne "backend_manifest.json" } |
  Sort-Object FullName |
  ForEach-Object {
    $relative = $_.FullName.Substring($OutRoot.Length).TrimStart("\") -replace "\\", "/"
    [ordered]@{
      path = $relative
      sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
      bytes = $_.Length
    }
  }

$manifest = [ordered]@{
  schema_version = "nullcs.desktop-backend.v1"
  generated_at_utc = [DateTime]::UtcNow.ToString("o")
  files = @($manifestFiles)
}

$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $OutRoot "backend_manifest.json") -Encoding UTF8
Assert-Bundle
Write-Host "[OK] prepared desktop backend resources at $OutRoot"
