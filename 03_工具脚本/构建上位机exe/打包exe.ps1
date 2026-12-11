# 本末 M6 上位机 —— 打包（默认出绿色版文件夹，-OneFile 出单文件）
#   用法：  powershell -ExecutionPolicy Bypass -File 打包exe.ps1
#           powershell -ExecutionPolicy Bypass -File 打包exe.ps1 -OneFile
#   产物：  ..\..\02_上位机\发布\本末M6_485上位机\本末M6_485上位机.exe   （绿色版，推荐分享）
#           ..\..\02_上位机\发布\本末M6_485上位机_单文件版.exe            （-OneFile）
param([switch]$OneFile)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent (Split-Path -Parent $here)     # 本末M6_上位机
$src  = Join-Path $root '02_上位机'
$out  = Join-Path $src  '发布'
$venv = Join-Path $here '_venv'
$py   = Join-Path $venv 'Scripts\python.exe'
$name = if ($OneFile) { '本末M6_485上位机_单文件版' } else { '本末M6_485上位机' }

Write-Host "== 1/4 准备构建环境 ==" -ForegroundColor Cyan
if (-not (Test-Path $py)) {
    $base = (Get-Command python -ErrorAction SilentlyContinue)
    if (-not $base) { throw "找不到 python，先装一个 3.9~3.13 的 Python 再运行本脚本" }
    & $base.Source -m venv $venv
    & $py -m pip install --upgrade pip -q -i https://repo.huaweicloud.com/repository/pypi/simple
}
$need = & $py -c "import importlib.util as u; print(0 if u.find_spec('PyInstaller') and u.find_spec('serial') else 1)"
if ($need -ne '0') {
    Write-Host '   安装 pyinstaller / pyserial ...'
    & $py -m pip install --timeout 20 --retries 1 pyinstaller pyserial -i https://repo.huaweicloud.com/repository/pypi/simple
}
Write-Host ("   python " + (& $py -c "import sys; print(sys.version.split()[0])") + " / pyinstaller " + (& $py -m PyInstaller --version))

Write-Host "== 2/4 清理旧产物 ==" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $out | Out-Null
$target = if ($OneFile) { Join-Path $out ($name + '.exe') } else { Join-Path $out $name }
Remove-Item $target -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "== 3/4 打包（约 30 秒）==" -ForegroundColor Cyan
$env:PYINSTALLER_CONFIG_DIR = Join-Path $here '.pyinstaller'
$mode = if ($OneFile) { '--onefile' } else { '--onedir' }
& $py -m PyInstaller --noconfirm --clean $mode --windowed --noupx `
    --name $name `
    --icon (Join-Path $src 'm6.ico') `
    --version-file (Join-Path $here 'version_info.txt') `
    --paths $src `
    --distpath $out `
    --workpath (Join-Path $here '.build') `
    --specpath (Join-Path $here '.build') `
    (Join-Path $src 'm6_host.py')
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败，看上面最后几行" }

Write-Host "== 4/4 完成 ==" -ForegroundColor Green
if ($OneFile) {
    Write-Host ("   " + $target)
    Write-Host ("   " + [math]::Round((Get-Item $target).Length / 1MB, 2) + " MB")
    Write-Host "   注意：单文件版每次启动要解压到 %TEMP%，部分安全软件会拦（报 Could not create temporary directory）。"
} else {
    Write-Host ("   " + (Join-Path $target '本末M6_485上位机.exe'))
    $mb = [math]::Round(((Get-ChildItem $target -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 2)
    Write-Host ("   整个文件夹 " + $mb + " MB，双击里面的 exe 即可；整个文件夹拷走就能用。")
    $zip = Join-Path $out '本末M6_485上位机_绿色版.zip'
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Compress-Archive -Path $target -DestinationPath $zip -CompressionLevel Optimal
    Write-Host ("   绿色版压缩包 " + [math]::Round((Get-Item $zip).Length / 1MB, 2) + " MB：" + $zip)
}
exit 0
