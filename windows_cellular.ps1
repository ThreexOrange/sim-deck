$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$accounts = [Windows.Networking.NetworkOperators.MobileBroadbandAccount,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
$cards = @(
    foreach ($accountId in $accounts::AvailableNetworkAccountIds) {
        try {
            $account = $accounts::CreateFromNetworkAccountId($accountId)
            $device = $account.CurrentDeviceInformation
            $iccid = $device.SimIccId
            if ($iccid) {
                $phones = @($device.TelephoneNumbers | Where-Object { $_ })
                [pscustomobject]@{
                    iccid = $iccid
                    provider = $account.ServiceProviderName
                    phone = ($phones -join ', ')
                }
            }
        } catch {
            continue
        }
    }
)
ConvertTo-Json -InputObject $cards -Compress
