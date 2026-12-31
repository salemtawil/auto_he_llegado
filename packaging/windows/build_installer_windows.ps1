$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$SpecPath = Join-Path $PSScriptRoot "auto_he_llegado.spec"
$InstallerScriptPath = Join-Path $PSScriptRoot "installer\auto_he_llegado.iss"
$DriveConfigScriptPath = Join-Path $PSScriptRoot "stage_drive_config.py"
$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss_fff"
$BuildSessionRoot = Join-Path $ProjectRoot "build\installer_windows_$Timestamp"
$BuildRoot = Join-Path $BuildSessionRoot "work"
$DistRoot = Join-Path $BuildSessionRoot "dist"
$DistAppRoot = Join-Path $DistRoot "AutoHeLlegado"
$ReleasesRoot = Join-Path $ProjectRoot "releases"
$SetupPath = Join-Path $ReleasesRoot "AutoHeLlegado_Setup_$Timestamp.exe"
$UpdateZipPath = Join-Path $ReleasesRoot "AutoHeLlegado_Update_$Timestamp.zip"
$EnvPath = Join-Path $ProjectRoot ".env"
$EnvExamplePath = Join-Path $ProjectRoot ".env.example"

function Get-PythonExe {
    $venvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        return $venvPython
    }
    return "python"
}

function Get-InnoSetupExe {
    $command = Get-Command "iscc.exe" -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    $commonPaths = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    )
    foreach ($candidate in $commonPaths) {
        if (Test-Path $candidate) {
            return $candidate
        }
    }

    throw "No se encontro ISCC.exe de Inno Setup. Instala Inno Setup 6 o agrega iscc.exe al PATH."
}

function Invoke-Step {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Label,
        [Parameter(Mandatory = $true)]
        [scriptblock]$Script
    )
    Write-Host ""
    Write-Host "==> $Label" -ForegroundColor Cyan
    & $Script
}

function Invoke-Python {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )
    $pythonExe = Get-PythonExe
    & $pythonExe @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Fallo comando Python: $pythonExe $($Arguments -join ' ')"
    }
}

function Remove-PathIfExists {
    param([Parameter(Mandatory = $true)][string]$PathValue)
    if (Test-Path $PathValue) {
        Remove-Item -LiteralPath $PathValue -Recurse -Force
    }
}

function Ensure-Directory {
    param([Parameter(Mandatory = $true)][string]$PathValue)
    if (-not (Test-Path $PathValue)) {
        New-Item -ItemType Directory -Path $PathValue | Out-Null
    }
}

function Assert-PathExists {
    param(
        [Parameter(Mandatory = $true)][string]$PathValue,
        [Parameter(Mandatory = $true)][string]$Message
    )
    if (-not (Test-Path $PathValue)) {
        throw $Message
    }
}

function Assert-InternalEnvExists {
    if (-not (Test-Path $EnvPath)) {
        throw "No se encontró .env en la raíz del proyecto. Este instalador interno requiere .env para Supabase. Crea .env antes de construir. No se imprimen secretos."
    }

    $values = @{}
    foreach ($line in Get-Content -Path $EnvPath -Encoding UTF8) {
        $trimmed = $line.Trim()
        if ([string]::IsNullOrWhiteSpace($trimmed) -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) {
            continue
        }
        $parts = $trimmed.Split("=", 2)
        $values[$parts[0].Trim()] = $parts[1].Trim().Trim('"').Trim("'")
    }

    $supabaseUrl = [string]($values["SUPABASE_URL"])
    $supabaseKey = [string]($values["SUPABASE_KEY"])
    $badMarkers = @("tu-proyecto", "tu-anon", "example.supabase.co", "xxxxx", "xxxx")
    $urlLooksBad = [string]::IsNullOrWhiteSpace($supabaseUrl) -or -not $supabaseUrl.StartsWith("https://") -or -not $supabaseUrl.Contains(".supabase.co")
    foreach ($marker in $badMarkers) {
        if ($supabaseUrl.ToLowerInvariant().Contains($marker)) {
            $urlLooksBad = $true
        }
    }
    if ($urlLooksBad) {
        throw "SUPABASE_URL en .env no parece real. Corrige .env antes de construir el instalador."
    }

    $keyLooksBad = [string]::IsNullOrWhiteSpace($supabaseKey)
    foreach ($marker in $badMarkers) {
        if ($supabaseKey.ToLowerInvariant().Contains($marker)) {
            $keyLooksBad = $true
        }
    }
    if ($keyLooksBad) {
        throw "SUPABASE_KEY en .env no parece real. Corrige .env antes de construir el instalador."
    }
}

function Copy-DirectoryContents {
    param(
        [Parameter(Mandatory = $true)][string]$SourcePath,
        [Parameter(Mandatory = $true)][string]$TargetPath
    )

    Assert-PathExists -PathValue $SourcePath -Message "No se encontro la carpeta requerida: $SourcePath"
    Remove-PathIfExists -PathValue $TargetPath
    Copy-Item -Path $SourcePath -Destination $TargetPath -Recurse -Force
}

function Initialize-InstallerRuntimeDirectories {
    $runtimeDirs = @(
        "logs",
        "exports",
        "updates",
        "updates\backups",
        "updates\update_logs",
        "updates\staging",
        "local_data",
        "local_data\config",
        "local_data\logs",
        "local_data\debug",
        "local_data\results",
        "local_data\results\screenshots",
        "local_data\failed_uploads",
        "local_data\temp_photos",
        "chrome_profiles"
    )
    foreach ($relativeDir in $runtimeDirs) {
        Ensure-Directory -PathValue (Join-Path $DistAppRoot $relativeDir)
    }
}

function New-UpdatePackageZip {
    param(
        [Parameter(Mandatory = $true)][string]$DestinationZipPath,
        [Parameter(Mandatory = $true)][string]$StageRoot
    )

    Remove-PathIfExists -PathValue $StageRoot
    Ensure-Directory -PathValue $StageRoot

    $rootFiles = @(
        "AutoHeLlegado.exe",
        "AutoHeLlegadoUploader.exe",
        "AutoHeLlegadoDebugInspector.exe",
        ".env.example"
    )
    foreach ($fileName in $rootFiles) {
        $sourcePath = Join-Path $DistAppRoot $fileName
        Assert-PathExists -PathValue $sourcePath -Message "Falta dist\AutoHeLlegado\$fileName"
        Copy-Item -Path $sourcePath -Destination (Join-Path $StageRoot $fileName) -Force
    }

    $directoriesToCopy = @(
        "_internal"
    )
    foreach ($directoryName in $directoriesToCopy) {
        Copy-DirectoryContents -SourcePath (Join-Path $DistAppRoot $directoryName) -TargetPath (Join-Path $StageRoot $directoryName)
    }

    $excludedPaths = @(
        (Join-Path $StageRoot ".env"),
        (Join-Path $StageRoot "updater\updater_config.json")
    )
    foreach ($excludedPath in $excludedPaths) {
        if (Test-Path $excludedPath) {
            Remove-Item -LiteralPath $excludedPath -Force
        }
    }

    if (Test-Path $DestinationZipPath) {
        Remove-Item -LiteralPath $DestinationZipPath -Force
    }

    Compress-Archive -Path (Join-Path $StageRoot "*") -DestinationPath $DestinationZipPath -CompressionLevel Optimal
}

Push-Location $ProjectRoot
try {
    Invoke-Step -Label "Validando precondiciones del instalador" -Script {
        Assert-InternalEnvExists
        Assert-PathExists -PathValue $EnvExamplePath -Message "No se encontro .env.example en la raiz del proyecto."
        Assert-PathExists -PathValue $InstallerScriptPath -Message "No se encontro packaging\windows\installer\auto_he_llegado.iss"
        Assert-PathExists -PathValue $DriveConfigScriptPath -Message "No se encontro stage_drive_config.py"
        Invoke-Python -Arguments @(
            $DriveConfigScriptPath,
            "--source-env", $EnvPath,
            "--project-root", $ProjectRoot
        )
    }

    Invoke-Step -Label "Validando tests previos" -Script {
        Invoke-Python -Arguments @("-m", "pytest", "tests", "-q")
    }

    Invoke-Step -Label "Compilando archivos Python clave" -Script {
        Invoke-Python -Arguments @("-m", "py_compile", "app_main.py")
        Invoke-Python -Arguments @("-m", "py_compile", "app_uploader.py")
        Invoke-Python -Arguments @("-m", "py_compile", "app_debug_inspector.py")
        Invoke-Python -Arguments @("-m", "py_compile", "ui\main_app\window.py")
    }

    Invoke-Step -Label "Preparando salida aislada del instalador" -Script {
        if ((Test-Path -LiteralPath $BuildSessionRoot) -or
            (Test-Path -LiteralPath $SetupPath) -or
            (Test-Path -LiteralPath $UpdateZipPath)) {
            throw "La salida de este build ya existe. Vuelve a ejecutar el script para generar otro identificador."
        }
        Ensure-Directory -PathValue $BuildRoot
        Ensure-Directory -PathValue $DistRoot
        Ensure-Directory -PathValue $ReleasesRoot
    }

    Invoke-Step -Label "Verificando PyInstaller e Inno Setup" -Script {
        Invoke-Python -Arguments @("-m", "PyInstaller", "--version")
        Invoke-Python -Arguments @(
            "-c",
            "import googleapiclient.discovery, googleapiclient.http, google.auth.transport.requests, google.oauth2.credentials, google.oauth2.service_account, google_auth_oauthlib.flow"
        )
        $null = Get-InnoSetupExe
    }

    Invoke-Step -Label "Generando build base con PyInstaller" -Script {
        Invoke-Python -Arguments @(
            "-m", "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath", $DistRoot,
            "--workpath", $BuildRoot,
            $SpecPath
        )
    }

    Invoke-Step -Label "Preparando layout instalable" -Script {
        Invoke-Python -Arguments @(
            $DriveConfigScriptPath,
            "--source-env", $EnvPath,
            "--project-root", $ProjectRoot,
            "--stage-root", $DistAppRoot
        )
        Copy-Item -Path $EnvExamplePath -Destination (Join-Path $DistAppRoot ".env.example") -Force
        Initialize-InstallerRuntimeDirectories
    }

    Invoke-Step -Label "Generando update zip del build" -Script {
        $updateStageRoot = Join-Path $BuildRoot "update_payload"
        New-UpdatePackageZip -DestinationZipPath $UpdateZipPath -StageRoot $updateStageRoot
    }

    Invoke-Step -Label "Construyendo instalador con Inno Setup" -Script {
        $isccExe = Get-InnoSetupExe
        & $isccExe `
            "/DDistAppDir=$DistAppRoot" `
            "/DOutputDir=$ReleasesRoot" `
            "/DOutputBaseFilename=AutoHeLlegado_Setup_$Timestamp" `
            "/DAppVersion=$Timestamp" `
            $InstallerScriptPath
        if ($LASTEXITCODE -ne 0) {
            throw "Fallo Inno Setup al generar el instalador."
        }
    }

    Invoke-Step -Label "Validando artefactos finales" -Script {
        Assert-PathExists -PathValue (Join-Path $DistAppRoot "AutoHeLlegado.exe") -Message "Falta dist\AutoHeLlegado\AutoHeLlegado.exe"
        Assert-PathExists -PathValue (Join-Path $DistAppRoot "_internal") -Message "Falta dist\AutoHeLlegado\_internal\"
        Assert-PathExists -PathValue (Join-Path $DistAppRoot "config") -Message "Falta la configuracion privada de Google Drive."
        Assert-PathExists -PathValue (Join-Path $DistAppRoot ".env") -Message "Falta dist\AutoHeLlegado\.env"
        Assert-PathExists -PathValue (Join-Path $DistAppRoot ".env.example") -Message "Falta dist\AutoHeLlegado\.env.example"
        Assert-PathExists -PathValue $SetupPath -Message "No se genero releases\AutoHeLlegado_Setup_$Timestamp.exe"
        Assert-PathExists -PathValue $UpdateZipPath -Message "No se genero releases\AutoHeLlegado_Update_$Timestamp.zip"
    }

    Write-Host ""
    Write-Host "Instalador generado:" -ForegroundColor Green
    Write-Host "  $SetupPath"
    Write-Host "Update zip generado:" -ForegroundColor Green
    Write-Host "  $UpdateZipPath"
}
finally {
    Pop-Location
}
