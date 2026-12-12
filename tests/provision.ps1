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

    foreach ($size in '8589934592','8589934592B','8388608K','8388608KB','8192M','8192MB','8G','8GB','"008GB"') {
        Assert-True ((Get-KiB $size) -eq 8388608) "8 GiB en KiB: $size"
    }
    Assert-True ((Get-KiB '1T') -eq 1073741824 -and (Get-KiB '2TB') -eq 2147483648L) 'terabytes'
    Assert-True ((Get-KiB '2047B') -eq 1 -and (Get-KiB '0K') -eq 0 -and (Get-KiB '0' -Memory) -eq '-') 'truncado y cero'
    Assert-True ((Get-KiB '1MB' -Memory) -eq 262144) 'minimo efectivo de memoria'
    Assert-True ((Get-KiB '18446744073709551615') -eq 18014398509481983L) 'limite UInt64 sin redondeo'
    foreach ($bad in '18446744073709551616','16777216TB','-1','1.5GB','8GiB','4PB','4 MB','00') {
        Assert-Blocked { Get-KiB $bad } 'Tamano WSL invalido'
    }
    # No hardware available. Preserve BOM, CRLF, foreign settings and the original units.
    $compatible = "[wsl2]`r`nmemory=8589934592`r`nswap=2097152K # keep`r`nother=test"
    $encoding = [Text.UTF8Encoding]::new($true)
    [IO.File]::WriteAllText($file, $compatible, $encoding)
    $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($file))
    $script:Answer = 'n'
    $existing = Set-WslPolicy $file $legacy
    Assert-True ([Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) -ceq $before) 'existente en bytes intacto'
    $script:LinuxCode = 0
    Start-Ubuntu 'Zml4dHVyZQ==' $existing $file
    Assert-True ($script:Calls[-1] -match 'Zml4dHVyZQ== - 8388608 - 2097152 [0-9]+$') 'limites efectivos en KiB'
    $unsupported = $compatible + "`r`nnetworkingMode=mirrored # keep"
    [IO.File]::WriteAllText($file, $unsupported, $encoding)
    $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($file))
    Assert-Blocked { Set-WslPolicy $file $legacy } 'Archivo original intacto'
    Assert-True ([Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) -ceq $before) 'rechazo legacy'
    $script:Answer = 's'
    $existing = Set-WslPolicy $file $legacy
    Assert-True (!$existing.networkingMode -and [IO.File]::ReadAllText($file) -ceq
                 $unsupported.Replace('networkingMode=', '# networkingMode=')) 'legacy usa NAT nativo'
    $null = Set-WslPolicy $file $legacy
    $backups = [IO.Directory]::GetFiles($dir, '*.bak')
    Assert-True ($backups.Count -eq 3 -and ($backups | Where-Object {
        [Convert]::ToBase64String([IO.File]::ReadAllBytes($_)) -ceq $before
    })) 'respaldo byte a byte y repeticion legacy'
    Assert-Blocked { Get-WslPlan "[wsl2]`nfirewall=false" $legacy } 'firewall'
    $script:Machine = @{TotalPhysicalMemory = 16GB; NumberOfLogicalProcessors = 8}
    $plan = Get-WslPlan "[wsl2]`nmemory=16777216T`nswap=18446744073709551614" $Support
    Assert-True (($plan.Changes -join ',') -ceq 'memory=8GB,swap=4GB') 'overflow de unidad o pagina de swap'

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

    # Actual redirected subprocess, real EOF cleanup, no WSL, packages or Windows UI.
    # A single fake WSL lifetime represents the only login, Bridge and an active Job.
    $script:Wsl = Join-Path $dir wsl
    $fake = @'
#!/bin/bash
set -eu
cd "${0%/*}"
echo "$*" >> calls
[[ $1 == --distribution && $2 == "Otra Ubuntu" ]] || exit 95
if [[ ${!#} == session ]]; then
    [[ $# == 7 && $5 == --exec ]] || exit 94
    echo "$$" > active
    printf .
    read -r _ || :
    mv active closed
    exit
fi
[[ -s active ]] && kill -0 "$(cat active)" || exit 93
if [[ $5 == --user ]]; then
    [[ $6 == root && $7 == --exec && $8 == /usr/bin/env && $9 == -i && ${10} == /usr/local/sbin/luchtar && ${11} == apt ]] || exit 92
    if read -r injected; then exit 91; fi
    cat active >> apt
    [[ ! -e fail ]] || { rm fail; exit 1; }
    exit 0
fi
[[ $# == 8 && $5 == --exec && $7 == open ]] || exit 90
echo "$8" >> menus
read -r code < codes
sed -i 1d codes
exit "$code"
'@
    [IO.File]::WriteAllText($script:Wsl, $fake)
    & /bin/chmod 700 $script:Wsl
    function Confirm-Packages($Name, $Packages) {
        Assert-True ($Name -ceq 'Otra Ubuntu') 'destino humano'
        $script:Proposals += $Packages
        $script:Job += [IO.File]::ReadAllText("$dir/active").Trim()
        if ($script:Drop) {
            & /bin/kill -TERM $script:Job[-1]
            Start-Sleep -Milliseconds 200
        }
        return $script:Proposals.Count -gt 1
    }
    $script:Proposals = @()
    $script:Job = @()
    [IO.File]::WriteAllText("$dir/codes", "0`n")
    Open-Luchtar 'Otra Ubuntu'
    Assert-True (![IO.File]::Exists("$dir/apt") -and !$script:Proposals.Count) 'apertura sin autorizacion'
    Assert-True ([IO.File]::Exists("$dir/closed")) 'salida y limpieza'
    [IO.File]::WriteAllText("$dir/fail", 'first')
    [IO.File]::WriteAllText("$dir/codes", "46`n46`n46`n42`n43`n41`n0`n")
    Open-Luchtar 'Otra Ubuntu'
    $closed = [IO.File]::ReadAllText("$dir/closed").Trim()
    $apt = [IO.File]::ReadAllLines("$dir/apt")
    Assert-True (($script:Proposals -join ',') -ceq 'unzip gpg,unzip gpg,unzip gpg,gh,adb,git') 'propuestas cerradas'
    Assert-True ($apt.Count -eq 5 -and !(($script:Job + $apt) -ne $closed)) 'misma sesion al cancelar, fallar, instalar y volver'
    Assert-True (([IO.File]::ReadAllLines("$dir/menus") -join ',') -ceq
        'home,home,AWS CLI v2,AWS CLI v2,AWS CLI v2,Git y GitHub,ADB,Git y GitHub') 'regreso automatico'
    Assert-True (![IO.File]::Exists("$dir/active")) 'fin de sesion'
    [IO.File]::WriteAllText("$dir/codes", "99`n")
    Assert-Blocked { Open-Luchtar 'Otra Ubuntu' } 'Revisa la instalacion'
    Assert-Blocked { Open-Luchtar 'otra" --user root' } 'invalido'
    $script:Drop = $true
    [IO.File]::WriteAllText("$dir/codes", "42`n")
    Assert-Blocked { Open-Luchtar 'Otra Ubuntu' } 'perdio la sesion'
    Assert-True ([IO.File]::ReadAllLines("$dir/apt").Count -eq 5) 'sin elevacion ante perdida de sesion o propuesta ajena'
} finally {
    [IO.Directory]::Delete($dir, $true)
}
