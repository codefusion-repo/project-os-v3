# Run with pwsh on the existing Linux CI runner. No WSL commands or host files.
. (Join-Path $PSScriptRoot '../provision.ps1')

function Assert-True($Condition, $Label) {
    if (!$Condition) { throw "Fallo de fixture: $Label" }
}
function Assert-Blocked([scriptblock]$Action, $Reason) {
    try { & $Action } catch {
        if ($_.Exception.Message -notmatch $Reason) { throw }
        return
    }
    throw "Se esperaba bloqueo: $Reason"
}
function Get-CimInstance { return $script:Machine }
function Read-Host { return $script:Answer }
function Start-Process([string]$FilePath, [string[]]$ArgumentList, [string]$Verb, [switch]$Wait, [switch]$PassThru) {
    $script:Enabled = $true
    Assert-True ($FilePath -eq $script:Wsl -and $Verb -eq 'RunAs' -and $Wait -and $PassThru) 'elevacion nativa'
    $script:Calls += "enable $ArgumentList"
    return @{ ExitCode = $script:EnableCode }
}
function Invoke-WslFixture {
    $script:Calls += "$args"
    $global:LASTEXITCODE = 0
    switch -Exact ("$args") {
        '--version' {
            if (!$script:Enabled) { $global:LASTEXITCODE = 1; return }
            return 'WSL 2.6.1.0'
        }
        '--status' { return 'WSL2' }
        '--help' { return '--install --name' }
        '--list --running --quiet' { return $script:Active }
        '--list --all --quiet' { return $script:Names }
        '--list --verbose' { return "* Otra Running 2" + [Environment]::NewLine + "  Luchtar Stopped $script:Generation" }
        '--install Ubuntu-24.04 --name Luchtar --version 2 --no-launch' { $script:Names = 'Luchtar'; return }
        '--terminate Luchtar' { return }
        default {
            if ($args[0] -ne '--distribution' -or $args[1] -ne 'Luchtar') { throw 'Destino inesperado' }
            $global:LASTEXITCODE = $script:LinuxCode
            $script:LinuxCode = 0
        }
    }
}

$script:Wsl = 'Invoke-WslFixture'
$script:Support = @{ Named = $true; Windows11 = $true; Network = $true; Modern = $true }
$legacy = @{ Windows11 = $false; Network = $false; Modern = $false }
$script:Calls = @()
$script:Enabled = $false
$script:EnableCode = 3010
Assert-Blocked { Initialize-Wsl } 'Reinicia Windows'
Assert-True ($script:Calls[-1] -match '--install --no-distribution') 'alta sin Ubuntu implicita'
$script:Enabled = $false
$script:EnableCode = 0
$null = Initialize-Wsl
$null = Initialize-Wsl
Assert-True (@($script:Calls -match '^enable ').Count -eq 2) 'WSL operativo no se reinstala'

$dir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$null = [IO.Directory]::CreateDirectory($dir)
$file = Join-Path $dir '.wslconfig'
try {
    foreach ($row in @(@(16,8,8,4,4), @(5.5,3,2,1,2), @(64,1,32,1,8))) {
        $script:Machine = @{TotalPhysicalMemory = $row[0] * 1GB; NumberOfLogicalProcessors = $row[1]}
        $plan = Get-WslPlan (New-WslConfig $Support) $Support
        Assert-True ($plan.Values.memory -eq "$($row[2])GB" -and $plan.Values.processors -eq $row[3] -and
                     $plan.Values.swap -eq "$($row[4])GB") 'recursos binarios'
        foreach ($setting in 'networkingMode=mirrored','firewall=true','autoProxy=true','dnsTunneling=true',
                             'vmIdleTimeout=3600000','autoMemoryReclaim=gradual') {
            Assert-True ($plan.Text.Contains($setting)) $setting
        }
    }
    Assert-True ((New-WslConfig $legacy) -notmatch 'networkingMode|firewall|autoProxy|dnsTunneling|vmIdleTimeout|experimental') 'NAT nativo'
    $script:Machine = @{TotalPhysicalMemory = 1GB; NumberOfLogicalProcessors = 1}
    Assert-Blocked { Set-WslPolicy $file $Support } 'RAM'
    Assert-True (!(Test-Path $file)) 'sin escritura con RAM invalida'
    $script:Machine = @{TotalPhysicalMemory = 16GB; NumberOfLogicalProcessors = 0}
    Assert-Blocked { Set-WslPolicy $file $Support } 'CPU'
    $script:Machine.NumberOfLogicalProcessors = 5
    $script:Active = 'Otra'
    Assert-Blocked { Set-WslPolicy $file $Support } 'Configuracion global pendiente'
    $script:Active = ''
    $same = [IO.File]::ReadAllText($file)
    $script:Machine = $null
    $null = Set-WslPolicy $file $Support
    Assert-True ([IO.File]::ReadAllText($file) -ceq $same) 'sin recalculo'
    $script:Answer = 's'
    $null = Set-WslPolicy $file $Support -UseNat
    Assert-True ([IO.File]::ReadAllText($file).Contains('networkingMode=nat')) 'fallback NAT'
    $original = @'
[wsl2]
memory=17GB
swap=0
swapFile=D:\\Custom.vhdx
networkingMode=NAT
firewall = false # keep
[experimental]
other=custom
'@
    [IO.File]::WriteAllText($file, $original)
    $script:Answer = 'n'
    Assert-Blocked { Set-WslPolicy $file $Support } 'Archivo original intacto'
    Assert-True ([IO.File]::ReadAllText($file) -ceq $original) 'rechazo'
    $script:Answer = 's'
    $values = Set-WslPolicy $file $Support
    Assert-True ([IO.File]::ReadAllText($file) -ceq $original.Replace('false','true')) 'solo firewall'
    $backups = [IO.Directory]::GetFiles($dir, '*.bak')
    Assert-True ($backups.Count -eq 2 -and ($backups | Where-Object { [IO.File]::ReadAllText($_) -ceq $original })) 'respaldo'
    $script:Calls = @()
    $script:Names = 'Otra'
    $script:Generation = 2
    Initialize-Luchtar
    Initialize-Luchtar
    Assert-True (@($script:Calls -match '^--install').Count -eq 1) 'unica alta'
    $script:Generation = 1
    Assert-Blocked { Initialize-Luchtar } 'destino'
    $script:LinuxCode = 75
    Start-Ubuntu 'Zml4dHVyZQ==' $values $file
    Assert-True (@($script:Calls -match '^--terminate Luchtar$').Count -eq 1) 'reinicio local'
    Assert-True (@($script:Calls -match '^--distribution Luchtar').Count -eq 2) 'verificacion despues del reinicio'
    Assert-True (!($script:Calls -match 'shutdown|unregister|--terminate Otra')) 'coexistencia'
} finally {
    [IO.Directory]::Delete($dir, $true)
}
