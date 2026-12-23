$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$here = "C:\Users\Administrator\AppData\Roaming\Tencent\Marvis\User\oAN1i2RehYoC8FsWqEjoLtEQNS78\workspace\conv_8f90c691fc764516947d051677dfb3ff\temp\build_v3"
Set-Location $here

$py = "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe"
$log = Join-Path $here "pack_v30.log"

& $py -m PyInstaller --onefile --noconsole --name "Earyu" --icon "app.ico" `
  --add-data "AutoSwitch.ps1;." `
  --add-data "GetDefaultPlayback.ps1;." `
  --add-data "qrcode.jpg;." `
  --add-data "app.ico;." `
  --hidden-import hid `
  --hidden-import pystray `
  --hidden-import pystray._win32 `
  --hidden-import PIL.Image `
  --hidden-import PIL.ImageDraw `
  --hidden-import PIL.ImageTk `
  --hidden-import tkinter `
  --hidden-import tkinter.ttk `
  --collect-submodules pystray `
  --distpath "$here\out30" `
  --workpath "$here\work30" `
  --noconfirm app.py *> $log

$exe = Join-Path $here "out30\Earyu.exe"
if (Test-Path $exe) {
  $i = Get-Item $exe
  ("BUILD_OK " + [math]::Round($i.Length/1MB,2) + " MB") | Out-File (Join-Path $here "result30.txt") -Encoding utf8
} else {
  "BUILD_FAIL" | Out-File (Join-Path $here "result30.txt") -Encoding utf8
  Get-Content $log -Tail 25
}
Get-Content (Join-Path $here "result30.txt")
