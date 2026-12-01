[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)]
    [string]$LocalAddress,
    [Parameter(Mandatory = $true)]
    [string]$InterfaceAlias,
    [ValidateRange(1, 65535)]
    [int]$Port = 10086
)

$ErrorActionPreference = 'Stop'
$dataPath = Join-Path $PSScriptRoot 'data'
$resultPath = Join-Path $dataPath 'firewall-result.json'

try {
    $parsedAddress = $null
    if (-not [System.Net.IPAddress]::TryParse($LocalAddress, [ref]$parsedAddress) -or
        $parsedAddress.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
        throw 'LocalAddress 必须是本机明确的 IPv4 地址'
    }
    if (-not (Test-Path -LiteralPath $dataPath -PathType Container)) {
        throw '请先运行 setup.py init 初始化配置'
    }
    $addresses = @(Get-NetIPAddress -InterfaceAlias $InterfaceAlias -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -eq $LocalAddress -and $_.InterfaceAlias -eq $InterfaceAlias })
    $networkProfiles = @(Get-NetConnectionProfile -InterfaceAlias $InterfaceAlias |
        Where-Object { $_.InterfaceAlias -eq $InterfaceAlias })
    if ($addresses.Count -ne 1 -or $networkProfiles.Count -ne 1) {
        throw '无法唯一确认指定网卡、IPv4 地址和网络配置文件'
    }
    $firewallProfile = switch ($networkProfiles[0].NetworkCategory.ToString()) {
        'Public' { 'Public' }
        'Private' { 'Private' }
        'DomainAuthenticated' { 'Domain' }
        default { throw '不支持当前网络配置文件' }
    }
    $ruleName = 'VMessAutoGateway-' + $Port + '-' + $LocalAddress.Replace('.', '-')
    if (-not $PSCmdlet.ShouldProcess("$InterfaceAlias $LocalAddress TCP/$Port ($firewallProfile)", '创建并核对防火墙规则')) {
        return
    }
    $rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
    if (-not $rule) {
        # 路由器通常保留手机公网源地址，因此允许任意远端，但严格限制本地网卡、地址和端口。
        New-NetFirewallRule -Name $ruleName -DisplayName "VMess TCP $Port" -Direction Inbound `
            -Action Allow -Protocol TCP -LocalPort $Port -LocalAddress $LocalAddress `
            -InterfaceAlias $InterfaceAlias -Profile $firewallProfile -RemoteAddress Any `
            -EdgeTraversalPolicy Block | Out-Null
    }
    $rule = Get-NetFirewallRule -Name $ruleName
    $portFilter = $rule | Get-NetFirewallPortFilter
    $addressFilter = $rule | Get-NetFirewallAddressFilter
    $interfaceFilter = $rule | Get-NetFirewallInterfaceFilter
    if ($rule.Enabled -ne 'True' -or $rule.Action -ne 'Allow' -or $rule.Direction -ne 'Inbound' -or
        ($portFilter.LocalPort -join ',') -ne [string]$Port -or
        [string]$portFilter.Protocol -notin @('TCP', '6') -or
        ($addressFilter.LocalAddress -join ',') -ne $LocalAddress -or
        ($addressFilter.RemoteAddress -join ',') -ne 'Any' -or
        ($interfaceFilter.InterfaceAlias -join ',') -ne $InterfaceAlias -or
        [string]$rule.Profile -ne $firewallProfile -or $rule.EdgeTraversalPolicy -ne 'Block') {
        throw '同名规则与预期范围不符，请人工核对'
    }
    @{ success = $true; port = $Port; protocol = 'TCP'; localAddress = $LocalAddress;
        interfaceAlias = $InterfaceAlias; profile = $firewallProfile } |
        ConvertTo-Json | Set-Content -LiteralPath $resultPath -Encoding UTF8
} catch {
    if (-not $WhatIfPreference -and (Test-Path -LiteralPath $dataPath -PathType Container)) {
        @{ success = $false; error = $_.Exception.Message } |
            ConvertTo-Json | Set-Content -LiteralPath $resultPath -Encoding UTF8
    }
    Write-Error $_.Exception.Message -ErrorAction Continue
    exit 1
}
