"""Windows IPv4 inventory and one explicitly owned Web inbound rule."""
from base64 import b64encode
import json
from ipaddress import ip_network
from uuid import UUID

from deployment.network import Adapter, matching_adapter, private_network
from deployment.service import run


INVENTORY = r"""
$rows = @(foreach ($nic in (Get-NetAdapter -IncludeHidden | Where-Object Status -eq 'Up')) {
  $index = $nic.ifIndex
  $profile = Get-NetConnectionProfile -InterfaceIndex $index -ErrorAction SilentlyContinue | Select-Object -First 1
  $profileName = [string]$profile.NetworkCategory
  if ($profileName -eq 'DomainAuthenticated') { $profileName = 'Domain' }
  $gw = Get-NetRoute -AddressFamily IPv4 -InterfaceIndex $index -ErrorAction SilentlyContinue |
    Where-Object DestinationPrefix -eq '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1
  $kind = if ($nic.InterfaceType -in 23,131 -or "$($nic.Name) $($nic.InterfaceDescription)" -match 'VPN|WireGuard|Wintun|TAP-Windows|OpenVPN') {
    'VPN / 隧道'
  } elseif ($nic.HardwareInterface -and -not $nic.Virtual) { '物理网卡' } else { '虚拟 / 其他网卡' }
  foreach ($ip in (Get-NetIPAddress -InterfaceIndex $index -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object AddressState -eq 'Preferred')) {
    @{ guid = [string]$nic.InterfaceGuid; alias = [string]$nic.Name; address = [string]$ip.IPAddress;
       prefix = [int]$ip.PrefixLength; gateway = [string]$gw.NextHop; dhcp = [string]$ip.PrefixOrigin;
       profile = $profileName; kind = $kind }
  }
})
ConvertTo-Json -InputObject $rows -Compress
"""


FIREWALL = r"""
$entry = [Console]::In.ReadToEnd() | ConvertFrom-Json
function Select-OwnedRule {
  $found = @(Get-NetFirewallRule -PolicyStore PersistentStore | Where-Object Name -eq $entry.name)
  if ($found.Count -gt 1) { throw 'unexpected duplicate rule' }
  if ($found.Count -eq 0) { return }
  $rule = $found[0]
  $program = $rule | Get-NetFirewallApplicationFilter
  if ($rule.Group -ne $entry.group -or $rule.Description -ne $entry.owner -or $program.Program -ne $entry.program) {
    throw 'ownership mismatch'
  }
  $rule
}
function Read-Rule($rule) {
  if (!$rule) { return $null }
  $scope = $rule | Get-NetFirewallAddressFilter
  $port = $rule | Get-NetFirewallPortFilter
  $nic = $rule | Get-NetFirewallInterfaceFilter
  $active = @(Get-NetFirewallRule -PolicyStore ActiveStore | Where-Object { $_.Name -eq $entry.name -and $_.Description -eq $entry.owner })
  $profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object { [string]$_.Name -eq [string]$rule.Profile })
  return @{ direction = [string]$rule.Direction; action = [string]$rule.Action; enabled = [string]$rule.Enabled;
            edge = [string]$rule.EdgeTraversalPolicy; profile = [string]$rule.Profile;
            protocol = [string]$port.Protocol; port = @($port.LocalPort); remote_port = @($port.RemotePort);
            local = @($scope.LocalAddress); remote = @($scope.RemoteAddress); interface = @($nic.InterfaceAlias);
            active = [bool]($active.Count -eq 1 -and $active[0].Enabled -eq 'True' -and $active[0].PrimaryStatus -eq 'OK' -and
                             $profiles.Count -eq 1 -and $profiles[0].Enabled -eq 'True') }
}
$rule = Select-OwnedRule
if ($entry.action -eq 'write') {
  if ($null -eq $entry.spec) {
    if ($rule) { Remove-NetFirewallRule -InputObject $rule }
  } else {
    $s = $entry.spec
    $params = @{ Direction = $s.direction; Action = $s.action; Enabled = $s.enabled; Profile = $s.profile.Split(',').Trim();
      EdgeTraversalPolicy = $s.edge; Program = $entry.program; InterfaceAlias = $s.interface;
      LocalAddress = $s.local; RemoteAddress = $s.remote; Protocol = $s.protocol;
      LocalPort = $s.port; RemotePort = $s.remote_port }
    if ($rule) { Set-NetFirewallRule -InputObject $rule @params | Out-Null }
    else { New-NetFirewallRule -Name $entry.name -DisplayName '引大调查 Web 中心（本安装）' -PolicyStore PersistentStore `
             -Group $entry.group -Description $entry.owner @params | Out-Null }
  }
  $rule = Select-OwnedRule
}
$result = Read-Rule $rule
if ($null -eq $result) { 'null' } else { ConvertTo-Json -InputObject $result -Compress }
"""


def powershell(script, payload=None):
    setup = "$ErrorActionPreference = 'Stop'; [Console]::InputEncoding = [Console]::OutputEncoding = [Text.Encoding]::UTF8;\n"
    command = b64encode((setup + script).encode("utf-16-le")).decode("ascii")
    result = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                 encoding="utf-8", input=json.dumps(payload), timeout=20)
    if result.returncode:
        raise RuntimeError("Windows 网络或防火墙查询/配置失败。请核对管理员权限、规则归属和本机策略。")
    try:
        return json.loads(result.stdout.lstrip("\ufeff"))
    except ValueError:
        raise RuntimeError("Windows 网络查询未返回可识别的结果。") from None


def network_adapters():
    result = []
    for row in powershell(INVENTORY):
        adapter = Adapter(**(row | {"guid": str(UUID(row["guid"]))}))
        try:
            private_network(adapter.subnet)
        except ValueError:
            continue
        result.append(adapter)
    return sorted(result, key=lambda row: (row.kind != "物理网卡", row.alias, row.address))


def rule_spec(config, adapters):
    if not config.network_firewall:
        return None
    adapter = matching_adapter(config, adapters)
    if (not adapter or adapter.profile != config.network_profile or not adapter.alias
            or any(char in adapter.alias for char in "*?[]")):
        raise ValueError("Windows 网络配置文件或接口身份已变化。请刷新并重新确认专属规则。")
    sources = [config.office_subnet]
    if config.forward_source and not private_network(config.forward_source).subnet_of(private_network(config.office_subnet)):
        sources.append(config.forward_source)
    return {"direction": "Inbound", "action": "Allow", "enabled": "True", "edge": "Block", "profile": adapter.profile,
            "protocol": "TCP", "port": [str(config.web_port)], "remote_port": ["Any"],
            "local": [adapter.address], "remote": sources, "interface": [adapter.alias]}


def same_rule(left, right):
    if left is None or right is None:
        return left is right
    def normalize_ip(value):
        value = str(value)
        if "/" not in value:
            return value
        network = ip_network(value)
        return str(network.network_address if network.prefixlen == network.max_prefixlen else network)
    def normalize(rule):
        return {key: sorted(normalize_ip(v) for v in value) if isinstance(value, list) else value
                for key, value in rule.items() if key != "active"}
    return normalize(left) == normalize(right)


class Firewall:
    def __init__(self, config, program):
        identity = config.require_installation_id()
        self.payload = {"name": "YindaWebCenter-Web-" + identity, "owner": "YindaWebCenter install " + identity,
                        "group": "YindaWebCenter.Web", "program": str(program)}

    def read(self):
        return powershell(FIREWALL, self.payload | {"action": "read"})

    def write(self, spec):
        actual = powershell(FIREWALL, self.payload | {"action": "write", "spec": spec})
        if not same_rule(actual, spec):
            raise RuntimeError("未能确认本安装防火墙规则已更新，请核对当前 Windows 策略。")
        return actual
