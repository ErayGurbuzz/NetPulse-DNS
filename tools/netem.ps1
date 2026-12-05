# NetPulse-DNS laboratory network emulator for backend egress traffic.
# Requires PowerShell, Docker Compose, iproute2 and NET_ADMIN in backend containers.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('set', 'reset', 'show')]
    [string]$Action,

    [ValidateSet('a', 'b', 'c', 'all')]
    [string]$Backend = 'all',

    [ValidateRange(0, 1000)]
    [int]$DelayMs = 0,

    [ValidateRange(0, 500)]
    [int]$JitterMs = 0,

    [ValidateRange(0, 100)]
    [int]$LossPercent = 0
)

$ErrorActionPreference = 'Stop'

if ($Action -eq 'set') {
    if (($DelayMs -eq 0) -and ($JitterMs -eq 0) -and ($LossPercent -eq 0)) {
        throw 'Provide -DelayMs, -JitterMs or -LossPercent, or use -Action reset.'
    }
    if (($JitterMs -gt 0) -and ($DelayMs -eq 0)) {
        throw 'Jitter requires a nonzero -DelayMs.'
    }
}

$services = if ($Backend -eq 'all') { @('app-a', 'app-b', 'app-c') } else { @("app-$Backend") }

foreach ($service in $services) {
    $base = @('compose', 'exec', '-T', '-u', '0', $service, 'tc', 'qdisc')
    if ($Action -eq 'show') {
        Write-Host "[$service] current outgoing queue:"
        & docker @base show dev eth0
        if ($LASTEXITCODE -ne 0) { throw "Could not inspect network configuration of $service." }
        continue
    }

    if ($Action -eq 'reset') {
        $current = & docker @base show dev eth0
        if ($LASTEXITCODE -ne 0) { throw "Could not inspect network configuration of $service." }
        if (($current -join "`n") -match '(?m)^qdisc netem\b') {
            & docker @base del dev eth0 root
            if ($LASTEXITCODE -ne 0) { throw "Could not clear netem for $service." }
            Write-Host "[$service] netem removed"
        } else {
            Write-Host "[$service] no netem rule to remove"
        }
        continue
    }

    $tcArgs = @('replace', 'dev', 'eth0', 'root', 'netem')
    if ($DelayMs -gt 0) {
        $tcArgs += @('delay', "${DelayMs}ms")
        if ($JitterMs -gt 0) {
            $tcArgs += @("${JitterMs}ms", 'distribution', 'normal')
        }
    }
    if ($LossPercent -gt 0) {
        $tcArgs += @('loss', "${LossPercent}%")
    }

    & docker @base @tcArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Could not set netem for $service. Check Docker and NET_ADMIN privileges."
    }
    Write-Host "[$service] applied: $($tcArgs -join ' ')"
}
