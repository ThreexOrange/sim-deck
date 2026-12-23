# Exercise the bundled helper with synthetic PnP snapshots only.
$ErrorActionPreference = 'Stop'
$source = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot '..\search_modem.ps1')
if ($source -match '/disable-device') { throw 'Search must not persist a disabled interface' }
$body = $source.Substring($source.IndexOf('$search = {'), $source.IndexOf('$result = & $search') - $source.IndexOf('$search = {'))
$body = $body -replace '(?s)\$admin = .*?::Administrator\)', '$admin = $script:elevated'
$body = $body.Replace('& $pnputil ', 'Invoke-FakeDeviceTool ')
if ($body.Contains('& $pnputil')) { throw 'Real device management cannot run in this test' }
. ([scriptblock]::Create($body))

$parentId = 'USB\VID_2C7C&PID_0900\TEST'
function Start-Sleep {}
function Get-WinEvent {
    if ($script:drops) {
        if ($script:repeat) { $script:seq++ }
        foreach ($n in $script:seq, 1) {
            [pscustomobject]@{RecordId=$n; Properties=@([pscustomobject]@{Value=$parentId})}
        }
    }
}
function Get-PnpDeviceProperty { [pscustomobject]@{Data=$script:claimedParent} }
function Get-PnpDevice {
    [pscustomobject]@{InstanceId=$parentId; Problem=0; Status='OK'}
    [pscustomobject]@{InstanceId='USB\VID_2C7C&PID_0900&MI_04\TEST'; Problem=0; Status='OK'}
    if ($null -ne $script:problem) {
        [pscustomobject]@{InstanceId='USB\VID_2C7C&PID_0900&MI_00\TEST'; Problem=$script:problem
            Status=$(if ($script:problem) {'Error'} else {'OK'}); Class='Net'}
    }
}
function Invoke-FakeDeviceTool {
    $script:actions += $args[0]
    if (!$script:stuck) { $script:problem = 0 }
    $script:LASTEXITCODE = 0
}
function Test-Search($fault, $expected, $action='', $adminMode=$true, $wrongParent=$false, $persistent=$false) {
    $script:elevated = $adminMode
    $script:claimedParent = if ($wrongParent) { 'OTHER' } else { $parentId }
    $script:problem = $fault
    $script:stuck = $persistent
    $script:actions = @()
    $code = & $search
    $actual = ($script:actions | Select-Object -Unique) -join ','
    if ($expected -ne $code -or $action -ne $actual) {
        throw "Problem $fault produced $code $actual instead of $expected $action"
    }
}
Test-Search 0 23 '' $false
Test-Search 22 20 '' $false
Test-Search 22 29 '/enable-device'
Test-Search 22 30 '/enable-device' -persistent $true
Test-Search 22 24 -wrongParent $true
Test-Search 10 31 '/restart-device'
Test-Search $null 29 '/scan-devices'
Test-Search $null 24 '/scan-devices' -persistent $true
$script:seq=2
$script:drops=$true
Test-Search 0 29 '' $false
$script:repeat=$true
Test-Search 0 20 '' $false
Test-Search 0 31 '/restart-device'
'11 hardware scenarios passed'
