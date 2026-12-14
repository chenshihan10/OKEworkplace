# OKEworkplace 安装包构建脚本（LEGACY：2.5.3 及更早的 Inno + pywebview 壳）
# 用法：powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
#
# 新的 Electron 正式包请用：cd desktop; npm run pack:nsis
# 本脚本保留用于旧版回滚包与对照验证，等 Electron 正式包替换安装版后再清理。
#
# 前提：dist\current 已是当前 VERSION 的 PyInstaller 产物（exe + _internal）。

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$version = (Get-Content (Join-Path $root 'VERSION') -Raw).Trim()

$payloadVersionFile = Join-Path $root 'dist\current\_internal\VERSION'
if (-not (Test-Path $payloadVersionFile)) {
    throw "未找到 $payloadVersionFile，请先打包 dist\current"
}
$payloadVersion = (Get-Content $payloadVersionFile -Raw).Trim()
if ($payloadVersion -ne $version) {
    throw "版本不一致：VERSION=$version，dist\current\_internal\VERSION=$payloadVersion"
}

$iscc = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
if (-not (Test-Path $iscc)) {
    $iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
}
if (-not (Test-Path $iscc)) {
    throw '未找到 Inno Setup 6 的 ISCC.exe，请先安装 Inno Setup 6'
}

& $iscc "/DMyAppVersion=$version" (Join-Path $PSScriptRoot 'OKEworkplace.iss')
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup 编译失败（exit $LASTEXITCODE）"
}

$setup = Join-Path $root "dist\installer\OKEworkplace_Setup_$version.exe"
Write-Host "安装包已生成：$setup"
