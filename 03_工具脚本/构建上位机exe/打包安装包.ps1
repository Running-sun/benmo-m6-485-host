# 打安装包：先用 Inno Setup 生成内层安装程序，再用 C# 外壳把内层包进去
#   - 内层（Inno）：真正干活的安装程序，向导/卸载/开始菜单都由它做
#   - 外壳（C#，requireAdministrator 清单）：双击立刻弹 UAC，解出内层并提权运行
#     （Inno 自己的 setup 外壳清单是 asInvoker，不会弹 UAC；而这台机器的 %TEMP%
#       指向 D:\TEMP\Temp，非提权进程在那里建目录会被拒 → 必须靠外壳先提权）
# 用法：先跑 打包exe.ps1 生成绿色版，再跑本脚本
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$iscc = Join-Path $here 'innosetup\ISCC.exe'
if (-not (Test-Path $iscc)) {
    foreach ($c in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe")) {
        if (Test-Path $c) { $iscc = $c; break }
    }
}
if (-not (Test-Path $iscc)) { throw "找不到 ISCC.exe：请把 Inno Setup 6 装到默认路径，或放到 $here\innosetup\" }

$root = Split-Path -Parent (Split-Path -Parent $here)
$out  = Join-Path $root '02_上位机\发布\安装包'
$inner = Join-Path $out '_inner'
New-Item -ItemType Directory -Force $inner | Out-Null
$ver = 'v1.3.0'

Write-Host "== 1/2 编译内层安装程序（Inno Setup）==" -ForegroundColor Cyan
& $iscc "/O$inner" '/Fsetup_inner' (Join-Path $here '安装包.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC 编译失败（exit $LASTEXITCODE）" }
$innerExe = Join-Path $inner 'setup_inner.exe'
if (-not (Test-Path $innerExe)) { throw "内层安装程序没生成：$innerExe" }

Write-Host "== 2/2 套上提权外壳（C# / requireAdministrator）==" -ForegroundColor Cyan
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { $csc = 'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe' }
if (-not (Test-Path $csc)) { throw "找不到 csc.exe（.NET Framework 4.x 自带）" }
$shell = Join-Path $here '安装器外壳'
$final = Join-Path $out ("本末M6_485上位机_安装程序_$ver.exe")
& $csc /nologo /target:winexe /platform:anycpu /optimize+ `
    "/win32manifest:$shell\admin.manifest" `
    "/win32icon:$root\02_上位机\m6.ico" `
    "/resource:$innerExe,M6SETUP" `
    "/out:$final" `
    "$shell\SetupLauncher.cs"
if ($LASTEXITCODE -ne 0) { throw "csc 编译失败（exit $LASTEXITCODE）" }

$f = Get-Item $final
Write-Host ("完成：" + $f.FullName + "  (" + [math]::Round($f.Length/1MB,2) + " MB)") -ForegroundColor Green
Write-Host ("  内层：" + $innerExe + "  (" + [math]::Round((Get-Item $innerExe).Length/1MB,2) + " MB)") -ForegroundColor DarkGray
exit 0
