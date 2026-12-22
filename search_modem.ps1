# Manual search only. Re-discover the target after elevation. Never accept
# device paths, port numbers or shell commands from the caller.
$ErrorActionPreference = 'Stop'
$search = {
    $ErrorActionPreference = 'Stop'
    $pnputil = Join-Path $env:SystemRoot 'System32\pnputil.exe'
    $admin = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    function Get-ModuleDevices {
        Get-PnpDevice -PresentOnly | Where-Object InstanceId -like 'USB\VID_2C7C&PID_0900*'
    }
    function Get-ModuleDrops([string]$instance) {
        $filter = @{LogName='Microsoft-Windows-Kernel-PnP/Device Management'; Id=1010; StartTime=(Get-Date).AddSeconds(-20)}
        Get-WinEvent -FilterHashtable $filter -ErrorAction SilentlyContinue |
            Where-Object { $_.Properties[0].Value -eq $instance }
    }

    $rescanned = $false
    $restarted = $false
    $enabled = $false
    $parent = $null
    for ($step = 0; $step -lt 25; $step++) {
        $devices = @(Get-ModuleDevices)
        $modems = @($devices | Where-Object InstanceId -like 'USB\VID_2C7C&PID_0900\*')
        if ($modems.Count -gt 1) { return 21 }
        if (!$modems.Count) {
            if (!$parent -and !$rescanned) {
                if (!$admin) { return 20 }
                & $pnputil /scan-devices | Out-Null
                if ($LASTEXITCODE -ne 0) { return 26 }
                $rescanned = $true
            }
            Start-Sleep -Milliseconds 600
            continue
        }
        $id = $modems[0].InstanceId
        if ($parent -and $parent -ne $id) { return 24 }
        $parent = $id
        $at = @($devices | Where-Object InstanceId -like 'USB\VID_2C7C&PID_0900&MI_04\*')
        $net = @($devices | Where-Object {
            $_.InstanceId -like 'USB\VID_2C7C&PID_0900&MI_00\*' -and $_.Class -eq 'Net'
        })
        if ($net.Count -gt 1 -or $at.Count -gt 1) { return 24 }
        if ([int]$modems[0].Problem -eq 22 -or ($at.Count -and [int]$at[0].Problem -eq 22)) { return 22 }
        if ($net.Count) {
            $target = $net[0].InstanceId
            if ((Get-PnpDeviceProperty -InstanceId $target -KeyName DEVPKEY_Device_Parent).Data -ne $id) { return 24 }
            if ([int]$net[0].Problem -eq 22) {
                if (!$admin) { return 20 }
                # Re-read PnP status even when pnputil reports success.
                if ($step -eq 0 -or !$enabled -or $step % 5 -eq 0) {
                    & $pnputil /enable-device $target | Out-Null
                    $enabled = $true
                }
                Start-Sleep -Milliseconds 600
                continue
            }
        }
        $failedStart = [int]$modems[0].Problem -eq 10 -or ($at.Count -and [int]$at[0].Problem -eq 10)
        $netFailed = $net.Count -and [int]$net[0].Problem -eq 10
        $healthy = $net.Count -and $at.Count -and $net[0].Status -eq 'OK' -and
            $at[0].Status -eq 'OK' -and $modems[0].Status -eq 'OK'
        if ($healthy) {
            if ($enabled -or $restarted -or $rescanned -or @(Get-ModuleDrops $id).Count -ge 2) { return 29 }
            return 23
        }
        if (!$admin) { return 20 }
        if (!$restarted -and ($failedStart -or $netFailed -or @(Get-ModuleDrops $id).Count -ge 2)) {
            # No persistent disable flag if the device vanishes during restart.
            $restartId = if ($netFailed -and !$failedStart) { $target } else { $id }
            & $pnputil /restart-device $restartId | Out-Null
            if ($LASTEXITCODE -ne 0) { return 25 }
            $restarted = $true
        } elseif (!$rescanned -and !$restarted) {
            & $pnputil /scan-devices /instanceid $id | Out-Null
            if ($LASTEXITCODE -ne 0) { return 26 }
            $rescanned = $true
        }
        Start-Sleep -Milliseconds 600
    }
    if ($enabled) { return 30 }
    if (!$parent) { return 0 }
    return 24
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
