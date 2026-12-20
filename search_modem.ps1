# This helper is only invoked by the manual search button. Recheck the live
# hardware after UAC and never accept a device path or port from the caller.
$ErrorActionPreference = 'Stop'
$search = {
    $ErrorActionPreference = 'Stop'
    $pnputil = Join-Path $env:SystemRoot 'System32\pnputil.exe'
    $admin = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    function Get-ModuleDrops([string]$instance, [int]$seconds) {
        $filter = @{LogName='Microsoft-Windows-Kernel-PnP/Device Management'; Id=1010; StartTime=(Get-Date).AddSeconds(-$seconds)}
        Get-WinEvent -FilterHashtable $filter -ErrorAction SilentlyContinue |
            Where-Object { $_.Properties[0].Value -eq $instance }
    }

    $devices = @(Get-PnpDevice -PresentOnly | Where-Object InstanceId -like 'USB\VID_2C7C&PID_0900*')
    $modems = @($devices | Where-Object InstanceId -like 'USB\VID_2C7C&PID_0900\*')
    if ($modems.Count -eq 0) {
        if (!$admin) { return 20 }
        & $pnputil /scan-devices | Out-Null
        if ($LASTEXITCODE -ne 0) { return 26 }
        return 0
    }
    if ($modems.Count -ne 1) { return 21 }
    $id = $modems[0].InstanceId
    $at = $devices | Where-Object InstanceId -like 'USB\VID_2C7C&PID_0900&MI_04\*'
    if ([int]$modems[0].Problem -eq 22 -or [int]$at.Problem -eq 22) { return 22 }
    $failedStart = [int]$modems[0].Problem -eq 10 -or [int]$at.Problem -eq 10
    $unstable = @(Get-ModuleDrops $id 20).Count -ge 2
    if (!$failedStart -and !$unstable -and $at) { return 23 }
    if (!$admin) { return 20 }
    if (!$failedStart -and !$unstable) {
        & $pnputil /scan-devices /instanceid $id | Out-Null
        if ($LASTEXITCODE -ne 0) { return 26 }
        return 0
    }
    if ($failedStart) {
        & $pnputil /restart-device $id | Out-Null
        if ($LASTEXITCODE -ne 0) { return 25 }
        Start-Sleep -Seconds 12
        if (@(Get-ModuleDrops $id 11).Count -lt 2) { return 29 }
    }

    # A failing RNDIS interface can keep the whole composite device cycling.
    # Only touch this modem's network function while the AT port is unusable.
    $net = @(Get-PnpDevice -PresentOnly | Where-Object {
        $_.InstanceId -like 'USB\VID_2C7C&PID_0900&MI_00\*' -and $_.Class -eq 'Net'
    })
    if ($net.Count -ne 1 -or [int]$net[0].Problem -eq 22) { return 24 }
    $target = $net[0].InstanceId
    if ((Get-PnpDeviceProperty -InstanceId $target -KeyName DEVPKEY_Device_Parent).Data -ne $id) { return 24 }
    $path = "HKLM:\SYSTEM\CurrentControlSet\Enum\$target"
    if ((Get-ItemProperty -LiteralPath $path).ConfigFlags -band 1) { return 22 }
    try {
        & $pnputil /disable-device $target | Out-Null
        if ($LASTEXITCODE -eq 0) {
            for ($step = 0; $step -lt 12; $step++) {
                Start-Sleep -Seconds 3
                if ($step -ge 2 -and @(Get-ModuleDrops $id 7).Count -eq 0) { break }
            }
        }
    } finally {
        # The interface may vanish mid-operation. Retry until Windows has
        # cleared CONFIGFLAG_DISABLED, even if the first enable call failed.
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            & $pnputil /enable-device $target | Out-Null
            $config = Get-ItemProperty -LiteralPath $path -ErrorAction SilentlyContinue
            if ($config -and !(1 -band $config.ConfigFlags)) { break }
            Start-Sleep -Milliseconds 300
        }
    }
    if ($attempt -eq 30) { return 30 }
    return 29
}
$result = & $search
if ($result -ne 20) { exit $result }
$command = 'try { exit (& {' + $search.ToString() + '}) } catch { exit 26 }'
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
try {
    $child = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -WindowStyle Hidden -PassThru -ArgumentList @(
        '-NoProfile', '-NonInteractive', '-EncodedCommand', $encoded)
    if (!$child.WaitForExit(100000)) { exit 27 }
    exit $child.ExitCode
} catch {
    if ($_.Exception.GetBaseException().NativeErrorCode -eq 1223) { exit 28 }
    throw
}
