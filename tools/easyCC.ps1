# easyCC 启动器：确认 WSL2、导入 easyCC 发行版、启动服务、用 Edge 应用窗口打开
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Data = Join-Path $env:LOCALAPPDATA "easyCC"
$Distro = "easyCC"
New-Item -ItemType Directory -Force -Path $Data | Out-Null
Add-Type -AssemblyName PresentationFramework
function Say($m) { [System.Windows.MessageBox]::Show($m, "easyCC") | Out-Null }

# 管理服务启动前 WSL 导入可能需要数分钟。让独立的 STA 线程刷新进度。
$progressState = [hashtable]::Synchronized(@{ Step = 1; Text = "检查 WSL 2"; Closed = $false })
$ui = [PowerShell]::Create()
$ui.Runspace = [RunspaceFactory]::CreateRunspace()
$ui.Runspace.ApartmentState = "STA"
$ui.Runspace.Open()
$ui.Runspace.SessionStateProxy.SetVariable("state", $progressState)
[void]$ui.AddScript({
  Add-Type -AssemblyName PresentationFramework
  $window = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" Title="easyCC" Width="460" Height="202"
  Background="#252529" Foreground="White" WindowStartupLocation="CenterScreen" ResizeMode="CanMinimize">
  <StackPanel Margin="24,20">
    <TextBlock Name="Stage" FontSize="17" FontWeight="SemiBold" />
    <TextBlock Name="Info" Foreground="#CCCCD1" FontSize="13" Margin="0,8,0,18"/>
    <ProgressBar Height="5" IsIndeterminate="True" Foreground="#E1E1E6" Background="#444449" BorderThickness="0"/>
  </StackPanel>
</Window>
'@)
  $elapsed = [Diagnostics.Stopwatch]::StartNew()
  $timer = New-Object Windows.Threading.DispatcherTimer
  $timer.Interval = [TimeSpan]::FromMilliseconds(200)
  $tick = {
    if ($state.Closed) { $timer.Stop(); $window.Close(); return }
    $window.FindName("Stage").Text = $state.Text
    $window.FindName("Info").Text = "步骤 $($state.Step) / 4     ·     已用 $([int]$elapsed.Elapsed.TotalSeconds) 秒"
  }
  $timer.Add_Tick($tick)
  $window.Add_Closing({ param($sender, $eventArgs)
    if (-not $state.Closed) { $eventArgs.Cancel = $true; $sender.WindowState = "Minimized" }
  })
  & $tick
  if (-not $state.Closed) { $timer.Start(); [void]$window.ShowDialog() }
})
$uiTask = $ui.BeginInvoke()

try {
  if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw "未找到 WSL。请在 Windows 可选功能中启用「适用于 Linux 的 Windows 子系统」和「虚拟机平台」，重启后再打开 easyCC。"
  }
  & wsl.exe --status *> $null
  if ($LASTEXITCODE -ne 0) {
    $progressState.Text = "等待确认安装 WSL 2"
    $answer = [Windows.MessageBox]::Show("easyCC 需要 Windows 的 WSL 2。现在请求管理员权限安装吗？安装后可能需要重启电脑。", "easyCC", "YesNo", "Question")
    if ($answer -ne "Yes") { exit 1 }
    $progressState.Text = "正在安装 WSL 2"
    $install = Start-Process wsl.exe -Verb RunAs -ArgumentList "--install --no-distribution" -Wait -PassThru
    if ($install.ExitCode -notin 0,3010) { throw "WSL 安装没有完成，请用管理员 PowerShell 运行 wsl --install --no-distribution。" }
    Say "请重启电脑，然后再次打开 easyCC 继续设置。"
    exit 0
  }
  $progressState.Step = 2
  $progressState.Text = "检查 easyCC 运行时"
  $list = (& wsl.exe -l -q) -replace "`0", ""
  if ($LASTEXITCODE -ne 0) { throw "读取 WSL 列表失败，请在 PowerShell 执行 wsl --update 后重试。" }
  if (-not ($list -match "^$Distro$")) {
    $progressState.Text = "首次导入运行时，可能需要几分钟"
    & wsl.exe --import $Distro (Join-Path $Data "wsl") (Join-Path $Here "easycc-wsl.tar.gz") --version 2
    if ($LASTEXITCODE -ne 0) { throw "导入失败，请检查系统盘剩余空间，并在 PowerShell 执行 wsl --update 后重试。" }
  }
  $progressState.Step = 3
  $progressState.Text = "正在启动 Docker 和网卡组件"
  [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
  $app = (& wsl.exe -d $Distro -- wslpath -a ((Join-Path $Here "app") -replace "\\", "/")).Trim()
  $whome = (& wsl.exe -d $Distro -- wslpath -a ($env:USERPROFILE -replace "\\", "/")).Trim()
  $roaming = (& wsl.exe -d $Distro -- wslpath -a ($env:APPDATA -replace "\\", "/") | Select-Object -Last 1)
  if (-not $roaming -or $LASTEXITCODE -ne 0) { $roaming = "$whome/AppData/Roaming" }
  & wsl.exe -d $Distro -u root -- /sbin/easycc-wsl-boot
  & wsl.exe -d $Distro -u root -- install -m 755 "$app/../bin/easycc-gateway" /usr/local/bin/easycc-gateway
  if ($LASTEXITCODE -ne 0) { throw "网卡组件安装失败，请确认已完整解压 easyCC。" }
  # Install on the management side even if the user already has a WSL distribution.
  & wsl.exe -d $Distro -u root -- cmp -s "$app/../bin/easycc-mihomo" /usr/local/bin/easycc-mihomo
  if ($LASTEXITCODE -ne 0) {
    & wsl.exe -d $Distro -u root -- install -m 755 "$app/../bin/easycc-mihomo" /usr/local/bin/easycc-mihomo
    if ($LASTEXITCODE -ne 0) { Say "独立中转组件安装失败，请确认已完整解压新版 easyCC。" }
  }
  $progressState.Step = 4
  $progressState.Text = "正在打开管理界面"
  $psi = New-Object System.Diagnostics.ProcessStartInfo "wsl.exe", "-d $Distro -u root -- env `"EASYCC_HOME=$whome/.easycc`" `"EASYCC_WINDOWS_APPDATA=$roaming`" EASYCC_WSL=1 HOME=/root python3 -I `"$app/manager/cbox_manager.py`" --no-open"
  $psi.RedirectStandardOutput = $true; $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
  $p = [System.Diagnostics.Process]::Start($psi)

  $url = $null
  $clock = [Diagnostics.Stopwatch]::StartNew()
  while ($clock.ElapsedMilliseconds -lt 60000) {
    $line = $p.StandardOutput.ReadLineAsync()
    if (-not $line.Wait([Math]::Max(1, 60000 - [int]$clock.ElapsedMilliseconds)) -or $null -eq $line.Result) { break }
    if ($line.Result -match "(http://127\.0\.0\.1:\d+/login\?k=[A-Za-z0-9_-]+)") { $url = $Matches[1]; break }
  }
  if (-not $url) {
    if (-not $p.HasExited) { $p.Kill() }
    throw "管理服务未能启动，请重新打开 easyCC。"
  }
  $drain = $p.StandardOutput.BaseStream.CopyToAsync([IO.Stream]::Null)
  # 4) Edge 应用窗口（Windows 10/11 自带）
  $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($edge) { Start-Process $edge "--app=$url --user-data-dir=`"$Data\edge`"" } else { Start-Process $url }
} catch {
  Say $_.Exception.Message
  exit 1
} finally {
  $progressState.Closed = $true
  $ui.EndInvoke($uiTask)
  $ui.Runspace.Close()
  $ui.Dispose()
}
$p.WaitForExit()
