# Installs, starts, updates and removes ClaWus on a throw-away computer (GitHub Actions).
# Do not run it on a computer whose ClaWus is in use: it closes and uninstalls it.
param([Parameter(Mandatory)][string]$Setup)
$ErrorActionPreference = 'Stop'
if (-not $env:GITHUB_ACTIONS) { throw 'only for GitHub Actions' }
$Setup = (Resolve-Path $Setup).Path
$app = "$env:LOCALAPPDATA\Programs\ClaWus"
$link = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\ClaWus.lnk"
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ClaWus'
New-Item -ItemType Directory -Force shots | Out-Null
function Check($ok, $what) { if ($ok) { "ok    $what" } else { throw "FAILED $what" } }
function Shot($name) {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  $i = New-Object System.Drawing.Bitmap $b.Width, $b.Height
  $g = [System.Drawing.Graphics]::FromImage($i)
  $g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
  $i.Save("$PWD\shots\$name.png")
}

# a stand-in CLI, to see that the first start finds it
$bin = "$env:RUNNER_TEMP\bin"
New-Item -ItemType Directory -Force $bin | Out-Null
Copy-Item "$env:SystemRoot\System32\whoami.exe" "$bin\agy.exe"
$env:PATH = "$bin;$env:PATH"

Add-Type -Namespace W -Name U -MemberDefinition '[DllImport("user32.dll")] public static extern bool PostMessage(System.IntPtr h, uint m, System.IntPtr w, System.IntPtr l);'
$ui = Start-Process $Setup -PassThru
foreach ($n in 1..30) { Start-Sleep 1; $ui.Refresh(); if ($ui.MainWindowHandle -ne 0) { break } }
Start-Sleep 2
Shot 'folder'
Check (-not (Test-Path $key)) 'the folder page waits for the user'
[void][W.U]::PostMessage($ui.MainWindowHandle, 0x111, [IntPtr]1, [IntPtr]0)      # the Install button
foreach ($n in 1..60) { Start-Sleep 1; if (Test-Path $key) { break } }
Start-Sleep 3
Shot 'setup'
Check (Test-Path "$app\ClaWus.exe") 'program installed'
Check (Test-Path $link) 'Start menu entry'
Check (Test-Path $key) 'listed under Apps'
Stop-Process -Id $ui.Id -Force

Start-Process "$app\ClaWus.exe"
Start-Sleep 25
Shot 'first-start'
Check (@(Get-Process ClaWus).Count -eq 1) 'ClaWus runs'
$s = Get-Content "$app\settings.json" -Raw | ConvertFrom-Json
$on = @($s.services.PSObject.Properties | Where-Object { $_.Value.enabled } | ForEach-Object Name)
"found on this computer: $($on -join ', ')"
Check ($on -contains 'antigravity') 'first start found the CLI'
Start-Process "$app\ClaWus.exe"
Start-Sleep 8
Check (@(Get-Process ClaWus).Count -eq 1) 'a second start does not add another ClaWus'

$before = (Get-FileHash "$app\settings.json").Hash
$p = Start-Process $Setup '/S' -PassThru -Wait
Check ($p.ExitCode -eq 0) 'update over the running ClaWus'
Check (-not (Get-Process ClaWus -ErrorAction SilentlyContinue)) 'the old one was closed'
Check ((Get-FileHash "$app\settings.json").Hash -eq $before) 'settings kept'

$p = Start-Process $Setup '/S /RESTART' -PassThru      # -Wait would also wait for the new ClaWus
[void]$p.WaitForExit(120000)
Start-Sleep 8
Check (@(Get-Process ClaWus -ErrorAction SilentlyContinue).Count -eq 1) 'a self-update starts ClaWus again'
if (-not (Test-Path "$app\clawus-tokens.db")) { Set-Content "$app\clawus-tokens.db" 'x' }
Set-Content "$app\clawus-tokens-damaged-20260101-000000.db" 'x'
Start-Process "$app\Uninstall.exe" '/S'
foreach ($n in 1..40) { Start-Sleep 1; if (-not (Test-Path $app)) { break } }
Check (-not (Test-Path $app)) 'uninstall removed the folder, with the token history and its damaged copy'
Check (-not (Test-Path $link)) 'uninstall removed the Start menu entry'
Check (-not (Test-Path $key)) 'uninstall removed the Apps entry'

# a folder of one's own, with a space in its name and a token history that was kept; an update without a folder
# stays there
$own = "$env:RUNNER_TEMP\My Apps\ClaWus"
New-Item -ItemType Directory -Force $own | Out-Null
Set-Content "$own\clawus-tokens.db" 'kept'
$p = Start-Process $Setup "/S /D=$own" -PassThru -Wait
Check (($p.ExitCode -eq 0) -and (Test-Path "$own\ClaWus.exe") -and -not (Test-Path $app)) 'installed into a chosen folder'
Check ((Get-Content "$own\clawus-tokens.db") -eq 'kept') 'the token history in it stayed'
Remove-Item "$own\_internal\logo-small.png"
$p = Start-Process $Setup '/S' -PassThru -Wait
Check ((Test-Path "$own\_internal\logo-small.png") -and -not (Test-Path $app)) 'the update went to the same folder'
Start-Process "$own\Uninstall.exe" '/S'
foreach ($n in 1..40) { Start-Sleep 1; if (-not (Test-Path $own)) { break } }
Check (-not (Test-Path $own) -and -not (Test-Path $key)) 'removed from the chosen folder'
