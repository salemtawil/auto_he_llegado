$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$SpecPath = Join-Path $PSScriptRoot "auto_he_llegado.spec"
$BuildRoot = Join-Path $ProjectRoot "build\portable_windows"
$DistRoot = Join-Path $ProjectRoot "dist"
$PortableRoot = Join-Path $DistRoot "AutoHeLlegado"
$ReleasesRoot = Join-Path $ProjectRoot "releases"
$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$ZipPath = Join-Path $ReleasesRoot "AutoHeLlegado_Windows_Portable_$Timestamp.zip"
$EnvPath = Join-Path $ProjectRoot ".env"

function Get-PythonExe {
    $venvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        return $venvPython
    }
    return "python"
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

function Assert-InternalEnvIsUsable {
    if (-not (Test-Path $EnvPath)) {
        throw "No se encontró .env en la raíz del proyecto. El portable interno requiere .env real para Supabase."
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
        throw "SUPABASE_URL en .env no parece real. Corrige .env antes de construir el portable."
    }

    $keyLooksBad = [string]::IsNullOrWhiteSpace($supabaseKey)
    foreach ($marker in $badMarkers) {
        if ($supabaseKey.ToLowerInvariant().Contains($marker)) {
            $keyLooksBad = $true
        }
    }
    if ($keyLooksBad) {
        throw "SUPABASE_KEY en .env no parece real. Corrige .env antes de construir el portable."
    }
}

function Copy-PortableAssetFromInternal {
    param(
        [Parameter(Mandatory = $true)][string]$RelativePath
    )

    $source = Join-Path $PortableRoot "_internal\$RelativePath"
    $target = Join-Path $PortableRoot $RelativePath
    Assert-PathExists -PathValue $source -Message "Falta recurso empaquetado en _internal: $RelativePath"
    Remove-PathIfExists -PathValue $target
    Copy-Item -Path $source -Destination $target -Recurse -Force
}

Push-Location $ProjectRoot
try {
    Invoke-Step -Label "Validando .env interno" -Script {
        Assert-InternalEnvIsUsable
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

    Invoke-Step -Label "Limpiando salidas anteriores del portable" -Script {
        Remove-PathIfExists -PathValue $BuildRoot
        Remove-PathIfExists -PathValue $PortableRoot
        Ensure-Directory -PathValue $DistRoot
        Ensure-Directory -PathValue $ReleasesRoot
    }

    Invoke-Step -Label "Verificando PyInstaller" -Script {
        Invoke-Python -Arguments @("-m", "PyInstaller", "--version")
    }

    Invoke-Step -Label "Generando build portable con PyInstaller" -Script {
        Invoke-Python -Arguments @(
            "-m", "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath", $DistRoot,
            "--workpath", $BuildRoot,
            $SpecPath
        )
    }

    Invoke-Step -Label "Creando carpetas runtime vacias" -Script {
        $runtimeDirs = @(
            "logs",
            "exports",
            "updates",
            "local_data",
            "local_data\config",
            "local_data\logs",
            "local_data\debug",
            "local_data\results",
            "local_data\results\screenshots",
            "local_data\failed_uploads",
            "local_data\temp_photos"
        )
        foreach ($relativeDir in $runtimeDirs) {
            Ensure-Directory -PathValue (Join-Path $PortableRoot $relativeDir)
        }
    }

    Invoke-Step -Label "Reflejando recursos requeridos al nivel raiz del portable" -Script {
        Copy-PortableAssetFromInternal -RelativePath "sql"

        $envExampleInternal = Join-Path $PortableRoot "_internal\.env.example"
        if (Test-Path $envExampleInternal) {
            Copy-Item -Path $envExampleInternal -Destination (Join-Path $PortableRoot ".env.example") -Force
        }
        Copy-Item -Path $EnvPath -Destination (Join-Path $PortableRoot ".env") -Force
    }

    Invoke-Step -Label "Validando contenido del portable" -Script {
        Assert-PathExists -PathValue (Join-Path $PortableRoot "AutoHeLlegado.exe") -Message "Falta dist\AutoHeLlegado\AutoHeLlegado.exe"
        Assert-PathExists -PathValue (Join-Path $PortableRoot "AutoHeLlegadoUploader.exe") -Message "Falta dist\AutoHeLlegado\AutoHeLlegadoUploader.exe"
        Assert-PathExists -PathValue (Join-Path $PortableRoot "AutoHeLlegadoDebugInspector.exe") -Message "Falta dist\AutoHeLlegado\AutoHeLlegadoDebugInspector.exe"
        Assert-PathExists -PathValue (Join-Path $PortableRoot "logs") -Message "Falta dist\AutoHeLlegado\logs\"
        Assert-PathExists -PathValue (Join-Path $PortableRoot "updates") -Message "Falta dist\AutoHeLlegado\updates\"
    }

    Invoke-Step -Label "Generando zip portable" -Script {
        if (Test-Path $ZipPath) {
            Remove-Item -LiteralPath $ZipPath -Force
        }
        Compress-Archive -Path $PortableRoot -DestinationPath $ZipPath -CompressionLevel Optimal
        Assert-PathExists -PathValue $ZipPath -Message "No se genero el zip final en releases\."
    }

    Write-Host ""
    Write-Host "Portable generado:" -ForegroundColor Green
    Write-Host "  $PortableRoot"
    Write-Host "Zip final:" -ForegroundColor Green
    Write-Host "  $ZipPath"
}
finally {
    Pop-Location
}
