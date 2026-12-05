# Build the exact PS2Recomp generator accepted by Gekko2's strict parser.
# Requires PowerShell, CMake, a C++20 compiler and Git (for CMake FetchContent).
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $PSScriptRoot "vendor\ps2recomp"),
    [string]$Configuration = "Release"
)
$ErrorActionPreference = "Stop"
$Commit = "e5636981a1c9de368f6b71e819c3dc188dfedbf4"
$Prefix = Join-Path $InstallDir "install"
$Manifest = Join-Path $Prefix "ps2recomp-toolchain.json"
$Analyzer = Join-Path $Prefix "bin\ps2_analyzer.exe"
$Recompiler = Join-Path $Prefix "bin\ps2_recomp.exe"

if ((Test-Path $Manifest) -and (Test-Path $Analyzer) -and (Test-Path $Recompiler)) {
    $Existing = Get-Content -Raw -LiteralPath $Manifest | ConvertFrom-Json
    if ($Existing.upstream_commit -eq $Commit) {
        Write-Host "Pinned PS2Recomp tools are already installed at $Prefix"
        exit 0
    }
    throw "A different PS2Recomp toolchain exists at $Prefix. Choose a fresh -InstallDir."
}
if (Test-Path $Prefix) {
    throw "Install prefix is not empty and has no valid manifest: $Prefix"
}
foreach ($Command in @("cmake", "git")) {
    if (-not (Get-Command $Command -ErrorAction SilentlyContinue)) {
        throw "$Command is required but was not found on PATH."
    }
}

$Temp = Join-Path ([System.IO.Path]::GetTempPath()) ("gekko2-ps2recomp-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $Temp | Out-Null
try {
    $Archive = Join-Path $Temp "ps2recomp.zip"
    $Unpack = Join-Path $Temp "source"
    $Url = "https://codeload.github.com/ran-j/PS2Recomp/zip/$Commit"
    Write-Host "Downloading pinned PS2Recomp $Commit"
    Invoke-WebRequest -Uri $Url -OutFile $Archive
    Expand-Archive -LiteralPath $Archive -DestinationPath $Unpack
    $Source = Get-ChildItem -LiteralPath $Unpack -Directory | Select-Object -First 1
    if (-not $Source) { throw "Downloaded source archive is empty." }
    $Build = Join-Path $Temp "build"
    cmake -S $Source.FullName -B $Build `
        "-DCMAKE_BUILD_TYPE=$Configuration" `
        -DPS2X_BUILD_RECOMP=ON `
        -DPS2X_BUILD_ANALYZER=ON `
        -DPS2X_BUILD_RUNTIME=OFF `
        -DPS2X_BUILD_TEST=OFF `
        -DPS2X_BUILD_STUDIO=OFF
    if ($LASTEXITCODE -ne 0) { throw "CMake configure failed." }
    cmake --build $Build --config $Configuration --target ps2_analyzer ps2_recomp --parallel
    if ($LASTEXITCODE -ne 0) { throw "PS2Recomp build failed." }
    cmake --install $Build --config $Configuration --prefix $Prefix
    if ($LASTEXITCODE -ne 0) { throw "PS2Recomp install failed." }
    if (-not (Test-Path $Analyzer)) { throw "Installed analyzer is missing: $Analyzer" }
    if (-not (Test-Path $Recompiler)) { throw "Installed recompiler is missing: $Recompiler" }
    $Data = [ordered]@{
        schema = 1
        upstream_commit = $Commit
        upstream_url = "https://github.com/ran-j/PS2Recomp"
        analyzer = "bin/ps2_analyzer.exe"
        recompiler = "bin/ps2_recomp.exe"
        sha256 = [ordered]@{
            analyzer = (Get-FileHash -Algorithm SHA256 -LiteralPath $Analyzer).Hash.ToLowerInvariant()
            recompiler = (Get-FileHash -Algorithm SHA256 -LiteralPath $Recompiler).Hash.ToLowerInvariant()
        }
        built_utc = [DateTime]::UtcNow.ToString("o")
    }
    $Json = $Data | ConvertTo-Json -Depth 5
    [System.IO.File]::WriteAllText($Manifest, $Json, [System.Text.UTF8Encoding]::new($false))
    Write-Host "Pinned tools installed successfully: $Prefix"
    Write-Host "Next: configure devkitPro/wut and chdman in the converter's Toolchain tab."
}
finally {
    Remove-Item -LiteralPath $Temp -Recurse -Force -ErrorAction SilentlyContinue
}
