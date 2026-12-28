# Run with pwsh on the existing Linux CI runner. No WSL commands or host files.
. (Join-Path $PSScriptRoot '../luchtar-install.ps1')

function Assert-True($Condition, $Label) {
    if (!$Condition) { throw "Fallo de fixture: $Label" }
}
# Check the published command's syntax without executing documentation in CI.
$readme = Get-Content -Raw (Join-Path $PSScriptRoot '../README.md')
$registration = [regex]::Match($readme, '(?m)^curl\.exe -fsSL[^\r\n]+')
Assert-True $registration.Success 'bloque de registro'
$parseErrors = $null
$null = [Management.Automation.Language.Parser]::ParseInput($registration.Value, [ref]$null, [ref]$parseErrors)
Assert-True (!$parseErrors) 'sintaxis del registro'

function Assert-Blocked([scriptblock]$Action, $Reason) {
    try { & $Action } catch {
        if ($_.Exception.Message -notmatch $Reason) { throw }
        return
    }
    throw "Se esperaba bloqueo: $Reason"
}
function Get-CimInstance($ClassName, $Filter, $ErrorAction) {
    if ($ClassName -eq 'Win32_OptionalFeature') {
        Assert-True ($Filter -eq "Name='VirtualMachinePlatform'") 'consulta VMP'
        return @{InstallState=$script:VmpState}
    }
    if ($ClassName -eq 'Win32_Process') {
        Assert-True ($Filter -eq 'ProcessId=42' -and $ErrorAction -eq 'Stop') 'fecha CIM del proceso WSL observado'
        return @{ Name = 'vmmemWSL'; CreationDate = $script:VmCreated }
    }
    return $script:Machine
}
function Get-Process($Name, $ErrorAction) {
    Assert-True ($Name -eq 'vmmemWSL') 'consulta solo VM WSL'
    if ($script:ResidualVm) { return @{ Id = 42 } }
}
function Read-Host($Prompt) {
    $script:Prompts++
    if ($Prompt -like 'Nombre de Ubuntu*') { return $script:Choice }
    if ($script:NewDistroOnConsent -and $Prompt -like 'Crear Ubuntu*') { $script:Names = 'Otra Ubuntu' }
    return $script:Answer
}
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
            if ($script:VersionCode) { $global:LASTEXITCODE = $script:VersionCode; return }
            if (!$script:Enabled) { $global:LASTEXITCODE = 1; return }
            return 'WSL 2.6.1.0'
        }
        '--help' { $global:LASTEXITCODE = -1; return '--install --name' }
        '--list --running --quiet' { return $script:Active }
        '--list --all --quiet' { return $script:Names }
        '--list --verbose' { return "* Otra Ubuntu Running 2" + [Environment]::NewLine + "  Luchtar Stopped $script:Generation" }
        '--install Ubuntu-24.04 --name Luchtar --version 2 --no-launch' {
            if ($script:InstallCode) { $global:LASTEXITCODE = $script:InstallCode; return }
            Assert-True ($script:Names -or !$script:ResidualVm) 'no crear sobre VM residual de un host vacio'
            $script:Names = if ($script:Names) { "Otra Ubuntu`nLuchtar" } else { 'Luchtar' }
            return
        }
        '--shutdown' {
            Assert-True (!$script:Names -and !$script:Active) 'sin parada global con distribuciones'
            if ($script:ShutdownCode) { $global:LASTEXITCODE = $script:ShutdownCode; return }
            $script:ResidualVm = $false
            return
        }
        '--terminate Luchtar' { return }
        default {
            if ($args[0] -ne '--distribution' -or $args[1] -notin 'Luchtar','Otra Ubuntu' -or
                '--exec' -notin $args) { throw 'Destino inesperado u OOBE interactivo' }
            if ($args[-2] -eq '/usr/bin/id') { return '1000' }
            if ($args[2] -eq '--cd') {
                $global:LASTEXITCODE = $script:Probe
                return
            }
            Assert-True ($args[2] -eq '--user' -and $args[3] -eq 'root') 'root desde Windows'
            $global:LASTEXITCODE = $script:LinuxCode
            if (!$script:LinuxCode -and !$script:Broken) { $script:Probe = 0 }
            $script:LinuxCode = 0
        }
    }
}

$script:Wsl = 'Invoke-WslFixture'
$script:AdministrativeDigest = 'a' * 64
$script:RegisteredRevision = 'a' * 40
$script:Support = @{ Named = $true; Windows11 = $true; Network = $true; Modern = $true }
$legacy = @{ Windows11 = $false; Network = $false; Modern = $false }
$script:Calls = @()
$script:Enabled = $false
$script:VmpState = 1
$script:Answer = 'n'
Assert-Blocked { Initialize-Wsl } 'WSL pendiente'
Assert-True (!$script:Enabled) 'no instalar sin consentimiento'
$script:Answer = 's'
$script:EnableCode = 3010
Assert-Blocked { Initialize-Wsl } 'Reinicia Windows'
Assert-True ($script:Calls[-1] -match '--install --no-distribution') 'alta sin Ubuntu implicita'
$script:Enabled = $false
$script:EnableCode = 0
$null = Initialize-Wsl
$null = Initialize-Wsl
Assert-True (@($script:Calls -match '^enable ').Count -eq 2) 'WSL operativo no se reinstala'
$script:VmpState = 2
$script:Answer = 'n'
$before = $script:Calls.Count
Assert-Blocked { Initialize-Wsl } 'WSL pendiente'
Assert-True ($script:Calls.Count -eq $before) 'VMP deshabilitado: rechazo sin iniciar WSL'
$script:Answer = 's'
Assert-Blocked { Initialize-Wsl } 'Reinicia Windows'
Assert-True ($script:Calls.Count -eq $before + 1 -and $script:Calls[-1] -match '^enable ') 'VMP: salida nativa 0 no permite continuar antes del reinicio'
$script:VmpState = 1
$feedback = Initialize-Wsl 6>&1 | Out-String
Assert-True ($feedback -notmatch 'Enter|UAC') 'apertura normal sin aviso de instalacion'
Assert-True ($script:Calls[-1] -eq '--version') 'continuidad con WSL habilitado'
$script:VersionCode = 3010
$before = $script:Calls.Count
Assert-Blocked { Initialize-Wsl } 'Reinicia Windows'
Assert-True ($script:Calls.Count -eq $before + 1 -and $script:Calls[-1] -eq '--version') 'no reinstalar ante reinicio pendiente de consulta nativa'
$script:VersionCode = 0

$dir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$null = [IO.Directory]::CreateDirectory($dir)
$env:USERPROFILE = $dir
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
    Assert-True (!(Test-Path $file) -and '--shutdown' -notin $script:Calls) 'sin escritura ni parada ajena'
    $script:Active = ''
    $null = Set-WslPolicy $file $Support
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
    Start-Ubuntu Luchtar 'Zml4dHVyZQ==' $existing $file existing ('a' * 40) 42
    Assert-True ($script:Calls[-1] -match 'Zml4dHVyZQ== - 8388608 - 2097152 a{40}:a{64}:42 1000$') 'limites efectivos en KiB'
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
    # Both sections use the same native keys. An absent firewall defaults to true.
    $script:Answer = 'n'
    foreach ($policy in @(
        "[experimental] # old`r`nNetworkingMode = `"NAT`"`r`nFirewall=1 # keep`r`nmemory=foreign",
        "[EXPERIMENTAL]`nnetworkingMode=mirrored`n[wsl2]`nfirewall=`"TrUe`"",
        "[experimental]`nnetworkingMode=NAT`n[other]`nfirewall=false",
        "[wsl2]`nkernelCommandLine=one \`ntwo`n# keep \`n[experimental]`nnetworkingMode=nat`nfirewall=tr`"u`"e"
    )) {
        [IO.File]::WriteAllText($file, $policy, $encoding)
        $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($file))
        $values = Set-WslPolicy $file $Support
        Assert-True ($values.networkingMode -in 'nat','mirrored' -and !$values.memory -and
            [Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) -ceq $before) 'alias compatible intacto'
    }
    foreach ($policy in @(
        "[experimental]`nfirewall=0`n[wsl2]`nFirewall=true",
        "[wsl2]`nnetworkingMode=mirrored`n[experimental]`nNetworkingMode=NAT",
        "[wsl2]`n[ other ]`nfirewall=false",
        "[experimental]`nfirewall=fal\`nse",
        "[experimental]`nfirewall=false ; invalid",
        "[wsl2]`nother=x\`n[other]`nfirewall=false"
    )) {
        [IO.File]::WriteAllText($file, $policy)
        Assert-Blocked { Set-WslPolicy $file $Support -UseNat } 'duplicada|ambigu'
        Assert-True ([IO.File]::ReadAllText($file) -ceq $policy) 'sin mutacion ambigua'
    }
    # F2: malformed boundaries must stop before consent or any copy/write,
    # with either LF or CRLF (except the deliberately bare CR).
    $isolated = Join-Path $dir 'f2.wslconfig'
    $quoted = "[wsl2]`nnetworkingMode=mirrored`nkernelCommandLine=`"tag=a\`n#b`"\`n[general]`nfirewall=false"
    $cases = @(
        "[wsl2]`nnetworkingMode=nat`n# note`r[general]`nfirewall=0",
        $quoted,
        ($quoted + "`n[experimental]`nfirewall=true"),
        ($quoted.Replace("`n","`r`n")),
        ($quoted.Replace('mirrored','nat'))
    )
    $filesBefore = [IO.Directory]::GetFiles($dir, '*.bak').Count
    foreach ($policy in $cases) {
        [IO.File]::WriteAllText($isolated, $policy, $encoding)
        $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($isolated))
        foreach ($useNat in $false,$true) {
            # Even an affirmative answer must not permit an ambiguous plan.
            $script:Answer = 's'
            Assert-Blocked { Set-WslPolicy $isolated $Support -UseNat:$useNat } 'ambigu'
            Assert-True ([Convert]::ToBase64String([IO.File]::ReadAllBytes($isolated)) -ceq $before -and
                [IO.Directory]::GetFiles($dir, '*.bak').Count -eq $filesBefore) 'F2 ambiguo sin efectos'
        }
    }
    $culture = [Threading.Thread]::CurrentThread.CurrentCulture
    try {
        [Threading.Thread]::CurrentThread.CurrentCulture = [Globalization.CultureInfo]::GetCultureInfo('tr-TR')
        foreach ($newline in "`n","`r`n") {
            $policy = @('[WSL2]','NETWORKINGMODE=MIRRORED','FIREWALL=TRUE # keep \','[experimental]','autoMemoryReclaim=gradual') -join $newline
            [IO.File]::WriteAllText($isolated, $policy, $encoding)
            $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($isolated))
            $values = Set-WslPolicy $isolated $Support
            Assert-True ($values.firewall -ceq 'true' -and $values.networkingMode -ceq 'mirrored' -and
                [Convert]::ToBase64String([IO.File]::ReadAllBytes($isolated)) -ceq $before) 'F2 true invariante intacto'
            $policy = $policy.Replace('FIREWALL=TRUE','FIREWALL=FALSE')
            [IO.File]::WriteAllText($isolated, $policy, $encoding)
            $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($isolated))
            $script:Answer = 'n'
            Assert-Blocked { Set-WslPolicy $isolated $Support -UseNat } 'Archivo original intacto'
            Assert-True ([Convert]::ToBase64String([IO.File]::ReadAllBytes($isolated)) -ceq $before -and
                [IO.Directory]::GetFiles($dir, '*.bak').Count -eq $filesBefore) 'F2 rechazo invariante'
            $script:Answer = 's'
            $values = Set-WslPolicy $isolated $Support -UseNat
            $filesBefore++
            Assert-True ($values.firewall -ceq 'true' -and $values.networkingMode -ceq 'nat' -and
                [IO.File]::ReadAllText($isolated) -ceq $policy.Replace('MIRRORED','nat').Replace('FALSE','true') -and
                [IO.Directory]::GetFiles($dir, '*.bak').Count -eq $filesBefore -and
                ([IO.Directory]::GetFiles($dir, 'f2.wslconfig.*.bak') | Where-Object {
                    [Convert]::ToBase64String([IO.File]::ReadAllBytes($_)) -ceq $before
                })) 'F2 correccion invariante con copia'
        }
    } finally {
        [Threading.Thread]::CurrentThread.CurrentCulture = $culture
        foreach ($copy in [IO.Directory]::GetFiles($dir, 'f2.wslconfig.*.bak')) { [IO.File]::Delete($copy) }
        [IO.File]::Delete($isolated)
    }
    $script:Answer = 'n'
    $nat = "[experimental]`nnetworkingMode=NAT`nfirewall=0 # keep"
    [IO.File]::WriteAllText($file, $nat)
    Assert-Blocked { Set-WslPolicy $file $Support } 'Archivo original intacto'
    Assert-True ([IO.File]::ReadAllText($file) -ceq $nat -and
        [IO.Directory]::GetFiles($dir, '*.bak').Count -eq 3) 'rechazo sin cambios ni copias'
    $script:Answer = 's'
    $null = Set-WslPolicy $file $Support
    Assert-True ([IO.File]::ReadAllText($file) -ceq $nat.Replace('=0','=true')) 'NAT antiguo protegido'
    $mixed = "[wsl2]`nnetworkingMode=mirrored`n[experimental]`nfirewall=false # keep`nother=custom"
    $plan = Get-WslPlan $mixed $Support
    Assert-True ($plan.Text -ceq $mixed.Replace('false','true')) 'mirrored tambien requiere firewall'
    [IO.File]::WriteAllText($file, $mixed)
    foreach ($script:Answer in 'n','s') {
        $script:LinuxCode = 76
        $reason = if ($script:Answer -eq 'n') { 'Archivo original intacto' } else { 'Comprueba la red NAT' }
        Assert-Blocked { Start-Ubuntu Luchtar 'Zml4dHVyZQ==' $plan.Values $file existing ('a' * 40) 42 } $reason
        if ($script:Answer -eq 'n') { Assert-True ([IO.File]::ReadAllText($file) -ceq $mixed) 'rechazo NAT' }
    }
    $values = Set-WslPolicy $file $Support
    $backups = [IO.Directory]::GetFiles($dir, '*.bak')
    Assert-True ($values.networkingMode -eq 'nat' -and $values.firewall -eq 'true' -and
        [IO.File]::ReadAllText($file) -ceq $mixed.Replace('mirrored','nat').Replace('false','true') -and
        $backups.Count -eq 5 -and ($backups | Where-Object { [IO.File]::ReadAllText($_) -ceq $mixed })) 'fallback y copia'
    $script:Machine = @{TotalPhysicalMemory = 16GB; NumberOfLogicalProcessors = 8}
    $plan = Get-WslPlan "[wsl2]`nmemory=16777216T`nswap=18446744073709551614" $Support
    Assert-True (($plan.Changes -join ',') -ceq 'memory=8GB,swap=4GB') 'overflow de unidad o pagina de swap'

    $script:Calls = @()
    & {
        function Get-ExecutionPolicy { return $policy }
        $policy = 'Bypass'
        Assert-Blocked { Assert-HostPolicy } 'politica'
        # The host, not this fixture, enforces Restricted and AllSigned on invocation.
        foreach ($policy in 'Restricted','AllSigned','RemoteSigned','Unrestricted') {
            Assert-HostPolicy
        }
        $bytes = [IO.File]::ReadAllBytes((Join-Path $PSScriptRoot '../luchtar-install.ps1'))
        function Invoke-RestMethod($Uri, $MaximumRedirection) {
            Assert-True ($MaximumRedirection -eq 0) 'sin redireccion'
            Assert-True ($Uri.EndsWith('/git/ref/heads/main')) 'solo REST de main'
            return @{object=@{sha=('b' * 40)}}
        }
        function Invoke-WebRequest($Uri, [switch]$UseBasicParsing, $MaximumRedirection, $TimeoutSec) {
            Assert-True ($UseBasicParsing -and $MaximumRedirection -eq 0 -and
                $Uri -ceq ("https://raw.githubusercontent.com/codefusion-repo/project-os-v3/" + ('b' * 40) + '/luchtar-install.ps1')) 'Raw binario del SHA exacto'
            return @{StatusCode=200; RawContentStream=[IO.MemoryStream]::new([byte[]]$bytes)}
        }
        Assert-True ((Get-OfficialMain) -ceq ('b' * 40)) 'entrada oficial'
        $bytes[0] = 0
        Assert-Blocked { Get-OfficialMain } 'main oficial'
    }
    $oldPath = $env:PATH
    $source = Join-Path $dir 'luchtar-install.ps1'
    $target = Join-Path $dir 'private path/luchtar.ps1'
    [IO.File]::WriteAllText($source, "'fixture'")
    $key = [PSCustomObject]@{Raw='%USERPROFILE%\Tools'; Writes=0}
    $key | Add-Member ScriptMethod GetValue { return $this.Raw }
    $key | Add-Member ScriptMethod GetValueKind { return 'ExpandString' }
    $key | Add-Member ScriptMethod SetValue {
        Assert-True ($args[2] -eq 'ExpandString') 'tipo de PATH'
        $this.Raw = $args[1]
        $this.Writes++
    }
    & {
      $adminFixture = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("# fixture`n"))
      $priorSource = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("'fixture'"))
      $official = $priorSource
      $script:RegistrationRequests = 0
      $script:RawRequests = 0
      $main = 'b' * 40
      $run = @{event='push'; head_branch='main'; head_sha=('b' * 40); status='completed'; conclusion='success'
               workflow_id=417662346; path='.github/workflows/selector-ci.yml'; id=42; run_attempt=1
               repository=@{id=1456935737}; head_repository=@{id=1456935737}}
      function Invoke-RestMethod($Uri, $MaximumRedirection) {
          $script:RegistrationRequests++
          if ($Uri -eq "$script:Repo/git/ref/heads/main") { return @{object=@{sha=$main}} }
          if ($Uri -ceq "$script:Repo/actions/runs?head_sha=$($run.head_sha)&event=push&branch=main&per_page=100") {
              return @{total_count=1; workflow_runs=@($run)}
          }
          throw "REST inesperado: $Uri"
      }
      function Invoke-WebRequest($Uri, [switch]$UseBasicParsing, $MaximumRedirection, $TimeoutSec) {
          $script:RawRequests++
          Assert-True ($UseBasicParsing -and $MaximumRedirection -eq 0 -and
              $Uri -match '^https://raw\.githubusercontent\.com/codefusion-repo/project-os-v3/[0-9a-f]{40}/') 'Raw oficial fijado'
          $value = if ($Uri -like '*/tools/wsl.py' -or $Uri -like '*/local-bridge/src/project_os_bridge/distribution.py') { $adminFixture }
              elseif ($Uri -like ("*/" + $run.head_sha + "/luchtar-install.ps1")) { $priorSource } else { $official }
          return @{StatusCode=200; RawContentStream=[IO.MemoryStream]::new([Convert]::FromBase64String($value))}
      }
      $script:Answer = 's'
      $script:Prompts = 0
      try {
        function luchtar { throw 'ajeno' }
        Assert-Blocked { Register-Luchtar $source $target $key } 'Conflicto'
        Remove-Item Function:luchtar
        Assert-True (!(Test-Path $target) -and !$key.Writes) 'sin reemplazar comando'
        $expectedDigest = Get-AdministrativeDigest ('b' * 40)
        $script:RegistrationRequests = 0
        $script:RawRequests = 0
        Register-Luchtar $source $target $key
        Assert-True ($script:RegistrationRequests -eq 1 -and $script:RawRequests -eq 3) 'registro: una revision REST y tres archivos Raw'
        Register-Luchtar $source $target $key
        Assert-True ($key.Writes -eq 1 -and $key.Raw -ceq ('%USERPROFILE%\Tools;' + (Split-Path $target))) 'PATH original y registro unico'
        $resolved = & "$PSHOME/pwsh" -NoProfile -Command '(Get-Command luchtar).Path; luchtar'
        Assert-True ($LASTEXITCODE -eq 0 -and $resolved[0] -ceq $target -and $resolved[1] -ceq 'fixture') 'resolucion en sesion nueva'
        Assert-True ($script:Prompts -eq 1) 'registro idempotente sin reconfirmar'
        $registered = Read-AdministrativeRecord $target
        Assert-True ($registered.Digest -ceq $expectedDigest -and $registered.Revision -ceq ('b' * 40)) 'evidencia y revision generadas al registrar'
        $receipt = Join-Path (Split-Path $target) 'administrative.sha256'
        $record = [IO.File]::ReadAllText($receipt)
        [IO.File]::WriteAllText($receipt, ('0' * 64) + ':' + ('f' * 64) + ':' + ('b' * 40))
        Assert-Blocked { Read-AdministrativeRecord $target } 'otro launcher'
        [IO.File]::WriteAllText($receipt, $record)
        $choiceFile = Join-Path (Split-Path $target) 'distribution.txt'
        [IO.File]::WriteAllText($choiceFile, 'Otra Ubuntu')
        $registeredPath = $env:PATH
        $main = 'c' * 40
        [IO.File]::WriteAllText($source, "'updated'")
        Assert-Blocked { Register-Luchtar $source $target $key } 'main oficial'
        $official = [Convert]::ToBase64String([IO.File]::ReadAllBytes($source))
        $run.event = 'pull_request'
        Assert-Blocked { Register-Luchtar $source $target $key } 'CI integrado'
        $run.event = 'push'
        $run.head_repository.id = 1
        Assert-Blocked { Register-Luchtar $source $target $key } 'CI integrado'
        $run.head_repository.id = 1456935737
        [IO.File]::Delete($receipt)
        Assert-Blocked { Register-Luchtar $source $target $key } 'Falta la evidencia'
        [IO.File]::WriteAllText($receipt, $record)
        $script:Answer = 'n'
        Assert-Blocked { Register-Luchtar $source $target $key } 'cancelado'
        Assert-True ([IO.File]::ReadAllText($target) -ceq "'fixture'") 'conservar anterior'
        $script:Answer = 's'
        $script:RegistrationRequests = 0
        $script:RawRequests = 0
        Register-Luchtar $source $target $key
        Assert-True ($script:RegistrationRequests -eq 2 -and $script:RawRequests -eq 4) 'renovacion: revision registrada exacta, sin historial'
        Register-Luchtar $source $target $key
        $backup = [IO.Directory]::GetFiles($dir, 'private path.*.bak')
        Assert-True ($backup.Count -eq 1 -and [IO.File]::ReadAllText($backup[0]) -ceq "'fixture'" -and
            [IO.File]::ReadAllText($target) -ceq "'updated'" -and $key.Writes -eq 1 -and
            $env:PATH -ceq $registeredPath -and [IO.File]::ReadAllText($choiceFile) -ceq 'Otra Ubuntu' -and
            $script:Prompts -eq 3) 'renovar una vez conservando PATH, copia y seleccion'
        # B was replaced but still has A's record. C must authenticate B.
        [IO.File]::WriteAllText($receipt, $record)
        $priorSource = $official
        $run.head_sha = $main
        $main = 'd' * 40
        [IO.File]::WriteAllText($source, "'next'")
        $official = [Convert]::ToBase64String([IO.File]::ReadAllBytes($source))
        Assert-Blocked { Read-AdministrativeRecord $target } 'otro launcher'
        function Read-Host($Prompt) {
            if ($Prompt -like 'Registro de otro launcher*') { return $run.head_sha }
            return 's'
        }
        [IO.File]::WriteAllText($target, 'unknown')
        Assert-Blocked { Register-Luchtar $source $target $key } 'No se acredito'
        Assert-True ([IO.File]::ReadAllText($target) -ceq 'unknown') 'no aceptar archivo no acreditado'
        [IO.File]::WriteAllText($target, "'updated'")
        Register-Luchtar $source $target $key
        Assert-True ((Read-AdministrativeRecord $target).Revision -ceq $main -and
            [IO.File]::ReadAllText($target) -ceq "'next'" -and $key.Writes -eq 1 -and
            $env:PATH -ceq $registeredPath -and [IO.File]::ReadAllText($choiceFile) -ceq 'Otra Ubuntu' -and
            [IO.Directory]::GetFiles($dir, 'private path.*.bak').Count -eq 2) 'recuperacion A B C'
        Remove-Item Function:Read-Host
        [IO.File]::Delete($target)
        $null = New-Item -ItemType SymbolicLink -Path $target -Target $source
        Assert-Blocked { Register-Luchtar $source $target $key } 'enlazado|Conflicto'
        [IO.File]::Delete($target)
        [IO.File]::WriteAllText($target, 'foreign')
        Assert-Blocked { Register-Luchtar $source $target $key } 'otro launcher'
        Assert-True ([IO.File]::ReadAllText($target) -ceq 'foreign') 'archivo ajeno'
        Set-Alias luchtar Get-Date
        Assert-Blocked { Assert-Resolution $target } 'Conflicto'
        Remove-Item Alias:luchtar
      } finally { $env:PATH = $oldPath }
    }

    # Execute the actual readiness probe against a temporary home and OS metadata.
    & {
        function Test-Probe {
            $probe = $args[-1].Replace('/etc/os-release', './os-release').Replace('/usr/local/sbin/luchtar', './entry')
            & /bin/sh -c $probe
        }
        $script:Wsl = 'Test-Probe'
        $oldHome = $env:HOME
        Push-Location $dir
        try {
            $env:HOME = $dir
            [IO.File]::WriteAllText("$dir/os-release", 'ID=other')
            Assert-Blocked { Test-Luchtar Luchtar } '24.04'
            [IO.File]::WriteAllText("$dir/os-release", "ID=ubuntu`nVERSION_ID=`"24.04`"`n")
            Assert-True (!(Test-Luchtar Luchtar)) 'falta instalar'
            $repoDir = "$dir/.local/share/luchtar/.git"
            $null = [IO.Directory]::CreateDirectory($repoDir)
            $null = [IO.Directory]::CreateDirectory("$dir/.local/bin")
            foreach ($bin in './entry','.local/bin/luchtar') {
                & /bin/touch $bin
                & /bin/chmod 700 $bin
            }
            $root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
            function Get-OfficialFile($Sha, $File) {
                return [Convert]::ToBase64String([IO.File]::ReadAllBytes((Join-Path $root $File)))
            }
            $script:AdministrativeDigest = Get-AdministrativeDigest ('a' * 40)
            $actual = & /usr/bin/python3 -ISB -c @'
import hashlib, runpy, sys
from pathlib import Path
root = Path(sys.argv[1])
bind = runpy.run_path(str(root / "tools/wsl.py"))["installed_source"]
policy_path = root / "local-bridge/src/project_os_bridge/distribution.py"
source = runpy.run_path(str(policy_path))["administrative_source"]((root / "tools/wsl.py").read_bytes(), policy_path.read_bytes())
Path("entry").write_bytes(bind(source, "worker"))
print(hashlib.sha256(source + b"\n").hexdigest())
'@ $root
            Assert-True ($actual -ceq $script:AdministrativeDigest) 'digest Windows coincide con bytes de Ubuntu'
            Assert-True ($LASTEXITCODE -eq 0 -and (Test-Luchtar Luchtar)) 'entrada actual reconocida'
            [IO.File]::Move("$dir/.local/bin/luchtar", "$dir/saved")
            Assert-True (Test-Luchtar Luchtar) 'restaurar launcher ausente como operador sin bootstrap'
            & /bin/touch "$repoDir/project-os-ui-pending"
            Assert-True (!(Test-Luchtar Luchtar)) 'alta interrumpida antes de publicar'
            [IO.File]::Move("$dir/saved", "$dir/.local/bin/luchtar")
            Assert-True (Test-Luchtar Luchtar) 'journal con launcher se resuelve sin bootstrap'
            [IO.File]::WriteAllText("$dir/entry", 'foreign')
            Assert-True (!(Test-Luchtar Luchtar)) 'entrada ajena no se despacha'
        } finally {
            Pop-Location
            $env:HOME = $oldHome
            $script:Wsl = 'Invoke-WslFixture'
        }
    }

    # Exercise the actual coordinator without replacing the later session fixtures.
    & {
        function Get-OfficialFile($Sha, $File) {
            Assert-True ($Sha -ceq $script:RegisteredRevision -and $File -eq 'provision.sh') 'payload de la revision registrada'
            $script:Downloads++
            return 'Zml4dHVyZQ=='
        }
        $script:CIRequests = 0
        $script:MainRequests = 0
        $script:CurrentMain = $script:RegisteredRevision
        $script:CIConclusion = 'success'
        function Invoke-RestMethod($Uri, $MaximumRedirection) {
            if ($Uri -ceq "$script:Repo/git/ref/heads/main") {
                Assert-True ($MaximumRedirection -eq 0) 'main sin redireccion'
                $script:MainRequests++
                return @{object=@{sha=$script:CurrentMain}}
            }
            Assert-True ($MaximumRedirection -eq 0 -and $Uri -ceq
                "$script:Repo/actions/runs?head_sha=$($script:RegisteredRevision)&event=push&branch=main&per_page=100") 'CI exacto, sin otra consulta'
            $script:CIRequests++
            $repo = @{id=1456935737}
            $run = @{id=42; run_attempt=1; workflow_id=417662346; path='.github/workflows/selector-ci.yml';
                event='push'; head_branch='main'; head_sha=$script:RegisteredRevision; repository=$repo; head_repository=$repo;
                status='completed'; conclusion=$script:CIConclusion}
            return @{total_count=1; workflow_runs=@($run)}
        }
        function Open-Luchtar($Name, $Selection, $Saved, $Prepared) {
            $script:Prepared += $Prepared
            $script:Opened += $Name
            [IO.File]::WriteAllText($Selection, $Name)
        }
        $script:Opened = @()
        $script:Prepared = @()
        $script:Names = 'Otra Ubuntu'
        $script:Generation = 2
        $script:Downloads = 0
        $script:LinuxCode = 75
        $script:Probe = 1
        $selection = Join-Path $dir 'selection'
        [IO.File]::WriteAllText($file, "[wsl2]`n")
        $script:Answer = 'n'
        Assert-Blocked { Start-Luchtar '' $selection } 'cancelada'
        Assert-True (!$script:Downloads -and !$script:CIRequests) 'sin descarga ni CI al cancelar'
        $script:Answer = 's'
        $null = [IO.Directory]::CreateDirectory("$dir/.cloud-init")
        [IO.File]::WriteAllText("$dir/.cloud-init/default.user-data", "fixture")
        Assert-Blocked { New-Luchtar } 'cloud-init'
        Assert-True (![bool]($script:Calls -match '^--install')) 'receta ajena bloquea el alta'
        [IO.File]::Delete("$dir/.cloud-init/default.user-data")
        $script:Support.Named = $false
        Assert-Blocked { New-Luchtar } 'Actualiza WSL'
        $script:Support.Named = $true
        $script:InstallCode = -1
        Assert-Blocked { New-Luchtar } 'No se confirmo el alta'
        Assert-True ($script:Calls[-1] -match '^--install' -and $script:Names -eq 'Otra Ubuntu') 'fallo real de alta'
        $script:InstallCode = 3010
        Assert-Blocked { New-Luchtar } 'Reinicia Windows'
        Assert-True ($script:Calls[-1] -match '^--install') 'sin consultar destino tras reinicio pendiente'
        $script:InstallCode = 0
        $script:CIConclusion = 'failure'
        $before = @($script:Calls -match '^--install').Count
        Assert-Blocked { Start-Luchtar '' $selection } 'CI integrado'
        Assert-True (@($script:Calls -match '^--install').Count -eq $before -and !$script:Downloads) 'CI fallido impide el alta'
        $script:CIConclusion = 'success'
        $script:CIRequests = 0
        $script:MainRequests = 0
        $before = $script:Prompts
        Start-Luchtar '' $selection
        Assert-True ($script:Prompts -eq $before + 2) 'seleccion existente y un consentimiento de alta; reinicio automatico'
        $before = $script:Prompts
        Start-Luchtar '' $selection
        Assert-True ($script:Prompts -eq $before) 'apertura directa sin volver a consentir'
        Assert-True ('--help' -notin $script:Calls -and @($script:Calls -match '^--install').Count -eq 3) 'un fallo, reinicio pendiente y una alta sin ayuda'
        Assert-True (@($script:Calls -match '^--terminate Luchtar$').Count -eq 1) 'reinicio local'
        $root = @($script:Calls -match '^--distribution Luchtar --user root')
        Assert-True ($root.Count -eq 2 -and $root[0].EndsWith(' new-approved') -and $root[1].EndsWith(' approved:1000')) 'OOBE y recuperacion root tras reinicio'
        Assert-True ($script:Downloads -eq 1 -and $script:CIRequests -eq 1 -and $script:MainRequests -eq 1 -and $script:Opened.Count -eq 2) 'un CI, un payload, apertura sana sin red'
        Assert-True (($script:Prepared -join ',') -ceq 'True,False') 'distinguir alta de inicio cotidiano'
        $script:Generation = 1
        Assert-Blocked { Start-Luchtar '' $selection } 'destino'
        Assert-Blocked { Start-Luchtar 'Otra' $selection } 'nombre'
        $script:Generation = 2
        $script:Probe = 2
        Assert-Blocked { Start-Luchtar 'Otra Ubuntu' $selection } '24.04'
        $script:Probe = 1
        $script:Broken = $true
        Assert-Blocked { Start-Luchtar 'Otra Ubuntu' $selection } 'predeterminado'
        $script:Broken = $false
        Start-Luchtar 'Otra Ubuntu' $selection
        Start-Luchtar '' $selection
        Assert-True (($script:Opened -join ',') -ceq 'Luchtar,Luchtar,Otra Ubuntu,Otra Ubuntu') 'destino seleccionado y recordado'
        [IO.File]::Delete($file)
        $Reparar = $true
        $before = $script:Downloads
        Start-Luchtar '' $selection
        Assert-True (!(Test-Path -LiteralPath $file) -and $script:Downloads -eq $before -and $script:Opened.Count -eq 5) 'reparar sin preparar root'
        $script:Probe = 1
        $script:Active = 'Otra'
        $before = $script:Prompts
        Assert-Blocked { Start-Luchtar '' $selection } 'Configuracion global pendiente'
        Assert-True ($script:Prompts -eq $before + 1) 'solo consentimiento global antes de la pausa'
        $script:Active = ''
        $script:Names = 'Luchtar'
        Assert-Blocked { Start-Luchtar '' $selection } 'nombre'
        Assert-True (!($script:Calls -match 'shutdown|unregister|--terminate Otra')) 'coexistencia'
        # A clean inventory can coexist with a residual shared VM.
        $script:Names = ''
        $script:ResidualVm = $true
        $script:VmCreated = $null
        $script:Probe = 1
        $script:LinuxCode = 75
        $script:Active = ''
        $script:Choice = 'Otra Ubuntu'
        $clean = Join-Path $dir 'clean-selection'
        [IO.File]::Delete($file)
        $script:Answer = 'n'
        $before = $script:Prompts
        $downloads = $script:Downloads
        $ci = $script:CIRequests
        $start = $script:Calls.Count
        $script:CurrentMain = 'b' * 40
        Assert-Blocked { Start-Luchtar '' $clean } 'main cambio desde el registro'
        Assert-True (!(Test-Path $file) -and $script:ResidualVm -and $script:Names -eq '' -and
            $script:Downloads -eq $downloads -and $script:CIRequests -eq $ci -and $script:Prompts -eq $before -and
            !($script:Calls[$start..($script:Calls.Count - 1)] -match '^--(install|shutdown|distribution)')) 'registro desfasado sin preparar ni modificar'
        $script:CurrentMain = $script:RegisteredRevision
        Assert-Blocked { Start-Luchtar '' $clean } 'Preparacion cancelada'
        Assert-True ($script:Prompts -eq $before + 1 -and !(Test-Path $file) -and $script:Downloads -eq $downloads -and $script:ResidualVm) 'rechazo del plan sin efectos'
        $script:Answer = 's'
        $script:NewDistroOnConsent = $true
        Assert-Blocked { Start-Luchtar '' $clean } 'Cambio el inventario WSL'
        Assert-True ($script:ResidualVm -and !(Test-Path $file) -and '--shutdown' -notin $script:Calls) 'no cerrar VM si aparece otra distribucion'
        $script:NewDistroOnConsent = $false
        $script:Names = ''
        $script:ShutdownCode = 1
        $start = $script:Calls.Count
        Assert-Blocked { Start-Luchtar '' $clean } 'No se pudo cerrar la VM WSL'
        Assert-True ($script:ResidualVm -and !(Test-Path $file) -and
            !($script:Calls[$start..($script:Calls.Count - 1)] -match '^--install')) 'fallo de cierre antes de escribir o crear'
        $script:ShutdownCode = 0
        $before = $script:Prompts
        $start = $script:Calls.Count
        Start-Luchtar '' $clean
        $calls = @($script:Calls[$start..($script:Calls.Count - 1)])
        Assert-True ([Array]::IndexOf($calls, '--shutdown') -ge 0 -and
            [Array]::IndexOf($calls, '--shutdown') -lt [Array]::IndexOf($calls, '--install Ubuntu-24.04 --name Luchtar --version 2 --no-launch') -and
            @($calls -eq '--shutdown').Count -eq 1 -and !$script:ResidualVm) 'parada global nativa antes del alta'
        Assert-True ($script:Prompts -eq $before + 1 -and [IO.File]::ReadAllText($clean) -eq 'Luchtar') 'alta limpia con un consentimiento de preparacion'
        # A live compatible installation does not need global maintenance or a fresh registration.
        $script:ResidualVm = $true
        $script:CurrentMain = 'b' * 40
        $mainRequests = $script:MainRequests
        $before = $script:Prompts
        $start = $script:Calls.Count
        Start-Luchtar '' $clean
        Assert-True ($script:Prompts -eq $before -and $script:MainRequests -eq $mainRequests -and
            '--shutdown' -notin $script:Calls[$start..($script:Calls.Count - 1)]) 'sin parada, red ni consentimiento para apertura sana'
        $script:CurrentMain = $script:RegisteredRevision
        $script:Probe = 1
        Assert-Blocked { Start-Luchtar '' $clean } 'No se confirmo el estado de la VM WSL'
        $modified = (Get-Item -Force -LiteralPath $file).LastWriteTimeUtc
        $script:VmCreated = $modified.AddSeconds(-1)
        $before = $script:Prompts
        $downloads = $script:Downloads
        $ci = $script:CIRequests
        $mainRequests = $script:MainRequests
        Assert-Blocked { Start-Luchtar '' $clean } 'Cambio global pendiente'
        Assert-True ($script:Prompts -eq $before -and $script:Downloads -eq $downloads -and
            $script:CIRequests -eq $ci -and $script:MainRequests -eq $mainRequests) 'cambio global posterior a la VM no autoriza preparacion'
        $script:VmCreated = $modified.AddSeconds(1)
        $start = $script:Calls.Count
        Start-Luchtar '' $clean
        Assert-True ($script:Prompts -eq $before + 1 -and $script:Downloads -eq $downloads + 1 -and
            $script:CIRequests -eq $ci + 1 -and $script:MainRequests -eq $mainRequests + 1 -and
            $script:Probe -eq 0 -and $script:Prepared[-1] -and
            !($script:Calls[$start..($script:Calls.Count - 1)] -match '^--(shutdown|install|terminate)')) 'renovacion con VM residual y fecha CIM valida, sin reinicio ni red adicional'
        $script:ResidualVm = $false
    }

    # Actual redirected subprocess, real EOF cleanup, no WSL, packages or Windows UI.
    # A single fake WSL lifetime represents the only login, Bridge and an active Job.
    $script:Wsl = Join-Path $dir wsl
    $fake = @'
#!/bin/bash
set -eu
cd "${0%/*}"
echo "$*" >> calls
case "$1" in
    --version)
        [[ -p /dev/stdin ]] || exit 88
        if IFS= read -r _; then exit 88; fi
        echo "WSL 2.6.1.0"; exit ;;
    --list) if [[ $2 == --verbose ]]; then echo "Otra Ubuntu Running 2"; else echo "Otra Ubuntu"; fi; exit ;;
esac
[[ $1 == --distribution && ( $2 == "Otra Ubuntu" || $2 == Luchtar ) ]] || exit 95
if [[ $5 == --exec && $6 == /bin/sh ]]; then exit 0; fi
if [[ $5 == --exec && $6 == /usr/bin/id ]]; then echo 1000; exit; fi
if [[ $3 == --user && $4 == root && -f broken-session ]]; then mv broken-session prepared; exit; fi
if [[ ${!#} == session ]]; then
    if [[ -f native-error ]]; then
        printf 'No distro.\r\nWsl/Service/WSL_E_DISTRO_NOT_FOUND\r\n' | /usr/bin/iconv -f UTF-8 -t UTF-16LE
        exit 255
    fi
    if [[ -f cold ]]; then
        echo attempt >> attempts
        if [[ -f transient ]]; then rm cold; exit 76; fi
        exit 75
    fi
    [[ ! -f broken-session ]] || exit 1
    [[ $# == 7 && $5 == --exec ]] || exit 94
    echo "$$" > active
    printf .
    read -r _ || :
    mv active closed
    if [[ -p bridge ]]; then
        printf +
        timeout 8 cat bridge >/dev/null || exit 88
        touch released
    fi
    exit
fi
[[ -s active ]] && kill -0 "$(cat active)" || exit 93
if [[ $6 == /usr/bin/python3 && $9 == --adb-guard ]]; then
    [[ $4 == '~' && $5 == --exec && $7 == -IB && $8 == .local/bin/luchtar && $# == 10 ]] || exit 88
    [[ ${10} == add || ${10} == remove ]] || exit 87
    printf .
    read -r _ || :
    exit
fi
if [[ $6 == /usr/bin/env && $7 == -i && $8 == LC_ALL=C && $9 == /usr/bin/apt-cache && ${10} == policy ]]; then
    [[ $# == 11 && ${11} == gh ]] || exit 89
    printf 'gh:\n  Installed: 2.0-1\n  Candidate: 2.1-1\n'
    exit
fi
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
    function Confirm-Packages($Name, $Packages, $Version) {
        Assert-True ($Name -ceq 'Otra Ubuntu') 'destino humano'
        if ($Version) { Assert-True ($Version -ceq '2.1-1') 'candidata exacta visible en Windows' }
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
    $savedFile = Join-Path $dir 'distribution.txt'
    $Reparar = $true
    Open-Luchtar 'Otra Ubuntu' $savedFile
    $Reparar = $false
    Assert-True ([IO.File]::ReadAllText($savedFile) -ceq 'Otra Ubuntu') 'destino tras login verificado'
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
        'repair,home,AWS CLI v2,AWS CLI v2,AWS CLI v2,Git y GitHub,ADB,Git y GitHub') 'regreso automatico'
    Assert-True (![IO.File]::Exists("$dir/active")) 'fin de sesion'
    & {
        $actions = [Collections.Generic.List[string]]::new()
        function Invoke-AndroidUsb($Name, $Mode, $Bus, $Target, [switch]$FromMenu) {
            $actions.Add($Mode)
            if (!$FromMenu -or $Bus -or $Name -cne 'Luchtar') { $actions.Add('invalid') }
            $guard = Start-IsolatedWsl $Name -AdbChange $(if ($Mode -eq 'Registrar') { 'add' } else { 'remove' })
            try {
                if ($guard.StandardOutput.BaseStream.ReadByte() -ne 46) { $actions.Add('invalid-guard') }
                $guard.StandardInput.Close()
                if (!$guard.WaitForExit(5000) -or $guard.ExitCode) { $actions.Add('failed-release') }
            } finally { $guard.Dispose() }
        }
        [IO.File]::WriteAllText("$dir/codes", "71`n72`n0`n")
        Open-Luchtar Luchtar
        Assert-True (($actions -join ',') -ceq 'Registrar,Revocar') 'guarded requests only'
        Assert-True (([IO.File]::ReadAllLines("$dir/menus")[-3..-1] -join ',') -ceq 'home,ADB,ADB') 'return to ADB'
    }
    [IO.File]::WriteAllText("$dir/codes", "99`n")
    Assert-Blocked { Open-Luchtar 'Otra Ubuntu' } 'Revisa la instalacion'
    Assert-Blocked { Open-Luchtar 'otra" --user root' } 'invalido'
    [IO.File]::WriteAllText("$dir/codes", "52`n62`n0`n")
    Open-Luchtar 'Otra Ubuntu'
    $calls = [IO.File]::ReadAllLines("$dir/calls")
    Assert-True (($calls -match ' apt upgrade gh 2[.]1-1$').Count -eq 1) 'upgrade exacto consentido'
    Assert-True (($calls -match ' apt install gh 2[.]1-1$').Count -eq 1) 'instalacion exacta consentida'
    $script:Drop = $true
    [IO.File]::WriteAllText("$dir/codes", "42`n")
    Assert-Blocked { Open-Luchtar 'Otra Ubuntu' } 'perdio la sesion'
    Assert-True ([IO.File]::ReadAllLines("$dir/apt").Count -eq 7) 'sin elevacion ante perdida de sesion o propuesta ajena'
    # Positive probe, failed login before any menu, explicit repair, then no-op.
    & {
        function Get-MainRevision { return $script:RegisteredRevision }
        function Get-IntegratedRun { return 42 }
        function Get-OfficialFile { return 'Zml4dHVyZQ==' }
        [IO.File]::WriteAllText("$dir/broken-session", 'fixture')
        [IO.File]::WriteAllText("$dir/codes", "0`n0`n")
        [IO.File]::WriteAllText($file, "[wsl2]`n")
        $Reparar = $false
        Assert-Blocked { Start-Luchtar '' $savedFile } 'Reparar'
        $Reparar = $true
        $script:Answer = 'n'
        Assert-Blocked { Start-Luchtar '' $savedFile } 'cancelada'
        Assert-True ([IO.File]::Exists("$dir/broken-session")) 'sin preparar al rechazar'
        $script:Answer = 's'
        Start-Luchtar '' $savedFile
        $Reparar = $false
        $before = $script:Prompts
        Start-Luchtar '' $savedFile
        $calls = [IO.File]::ReadAllLines("$dir/calls")
        Assert-True ($script:Prompts -eq $before -and @($calls -match '^--distribution Otra Ubuntu --user root').Count -eq 1 -and
            ([IO.File]::ReadAllLines("$dir/menus")[-2..-1] -join ',') -ceq 'repair,home') 'recuperacion y apertura sana'
    }

    # A failed boot can retry only the isolated session, never a menu or root action.
    [IO.File]::WriteAllText("$dir/cold", 'fixture')
    [IO.File]::WriteAllText("$dir/transient", 'fixture')
    [IO.File]::WriteAllText("$dir/codes", "0`n")
    $before = [IO.File]::ReadAllLines("$dir/menus").Count
    & /usr/bin/mkfifo "$dir/bridge"
    Open-Luchtar 'Otra Ubuntu'
    Assert-True ([IO.File]::ReadAllLines("$dir/menus").Count -eq ($before + 1)) 'reintento antes del menu'
    $held = [int][IO.File]::ReadAllText("$dir/closed")
    & /bin/kill -0 $held
    Assert-True (!$LASTEXITCODE) 'el proceso WSL sigue tras cerrar la interfaz'
    & /usr/bin/timeout 3 /bin/sh -c 'echo stop > "$1"' sh "$dir/bridge"
    Assert-True (!$LASTEXITCODE) 'liberar el proceso al detener Bridge'
    Remove-Item -LiteralPath "$dir/bridge","$dir/transient"
    [IO.File]::WriteAllText("$dir/cold", 'fixture')
    $retry = $false
    $Reparar = $true
    Assert-Blocked { Open-Luchtar 'Otra Ubuntu' $savedFile $null $false ([ref]$retry) } 'Arranque'
    $Reparar = $false
    Assert-True (!$retry -and [IO.File]::ReadAllLines("$dir/attempts").Count -eq 3) 'fallo persistente sin preparar'
    Assert-True ([IO.File]::Exists("$dir/released")) 'fin de la espera'
    Assert-True ([IO.File]::ReadAllLines("$dir/menus").Count -eq ($before + 1)) 'sin repetir el menu'
    Remove-Item -LiteralPath "$dir/cold"

    # Check the actual raw command line, not just argv after the Unix parser.
    # WSL on Windows rejected quotes around the simple name during E01.
    foreach ($name in 'Luchtar','Otra Ubuntu') {
        $expected = if ($name -eq 'Luchtar') { 'Luchtar' } else { '"Otra Ubuntu"' }
        $session = Start-IsolatedWsl $name
        try {
            Assert-True ($session.StartInfo.CreateNoWindow) 'sesion sin consola propia ni compartida'
            Assert-True ($session.StartInfo.Arguments -ceq "--distribution $expected --cd / --exec /usr/local/sbin/luchtar session") 'argumento session sin comillas innecesarias'
            Assert-True ($session.StandardOutput.BaseStream.ReadByte() -eq 46) 'sesion con nombre exacto'
            $apt = Start-IsolatedWsl $name 'git'
            try {
                Assert-True ($apt.StartInfo.Arguments -ceq "--distribution $expected --cd / --user root --exec /usr/bin/env -i /usr/local/sbin/luchtar apt git") 'argumento apt sin comillas innecesarias'
                $apt.StandardInput.Close()
                $apt.WaitForExit()
                Assert-True ($apt.ExitCode -eq 0) 'apt en sesion exacta'
            } finally { $apt.Dispose() }
        } finally {
            $session.StandardInput.Close()
            $session.WaitForExit()
            $session.Dispose()
        }
    }
    [IO.File]::WriteAllText("$dir/native-error", 'fixture')
    $unselected = Join-Path $dir 'native-error-selection'
    Assert-Blocked { Open-Luchtar 'Luchtar' $unselected } 'Wsl/Service/WSL_E_DISTRO_NOT_FOUND'
    Assert-True (!(Test-Path $unselected)) 'fallo nativo no acredita sesion ni seleccion'
} finally {
    [IO.Directory]::Delete($dir, $true)
}

# Isolate command doubles from the installer's existing tests.
& {
    $fingerprint = '71659b124b995a1df39f6aca94a88703a2464d854a51c579da7e4954a103f645'
    $phone = @{InstanceId='USB\VID_1234&PID_ABCD\TestPhone1'; BusId='1-3'; PersistedGuid='fixture'; ClientIPAddress=$null; IsForced=$false}
    Assert-True ((Get-UsbIdentity $phone) -ceq $fingerprint) 'misma huella Windows y WSL'
    $other = $phone.Clone()
    $other.InstanceId = 'USB\VID_1234&PID_ABCD\OtherPhone'
    Assert-True (!(Find-TrustedUsb @($other) $fingerprint)) 'otro telefono en el mismo puerto'
    $other.BusId = '1-9'
    $other.InstanceId = $phone.InstanceId
    Assert-True (!(Find-TrustedUsb @($phone,$other) $fingerprint)) 'rechazar serie duplicada'
    $other.InstanceId = 'USB\VID_1234&PID_ABCD\7&1aaa&0&4'
    Assert-True (!(Get-UsbIdentity $other)) 'no confiar en ruta de Windows'
    $other = $phone.Clone()
    $other.PersistedGuid = $null
    Assert-True (!(Find-TrustedUsb @($other) $fingerprint)) 'no compartir automaticamente'
    $calls = [Collections.Generic.List[string]]::new()
    function Get-WslText { return 'Distro' }
    function Get-UsbInventory { return $phone }
    function Invoke-Usbipd($Arguments) {
        $calls.Add($Arguments)
    }
    function Invoke-UsbEntry($Name, $Action) {
        if ($Action -eq 'usb-state') { return $requested }
        $calls.Add($Action)
    }
    function Invoke-UsbInventoryHint { 'ready' }
    $requested = 'idle'
    Sync-TrustedUsb 'Distro'
    Assert-True (!$calls.Count) 'ningun attach fuera de sesion'
    $requested = $fingerprint
    Sync-TrustedUsb 'Otra'
    Assert-True (!$calls.Count) 'no iniciar una distribucion parada'
    Sync-TrustedUsb 'Distro'
    $phone.ClientIPAddress = '127.0.0.1'
    Sync-TrustedUsb 'Distro'
    $phone.ClientIPAddress = $null
    $phone.BusId = '2-7'
    Sync-TrustedUsb 'Distro'
    Assert-True (($calls -join ',') -ceq 'attach --wsl Distro --busid 1-3,usb-grant,usb-grant,attach --wsl Distro --busid 2-7,usb-grant') 'reutilizacion y cambio de puerto'
    $old = $phone.Clone()
    $phone.BusId = '1-4'
    Assert-Blocked { Connect-TrustedUsb 'Distro' $fingerprint $old } 'Cambio el destino'
    Assert-True ($calls.Count -eq 5) 'rechazo sin envio tras cambio de puerto'
}

& {
    $calls = [Collections.Generic.List[string]]::new()
    function Invoke-UsbEntry($Name, $Action) {
        Assert-True ($Name -eq 'Distro' -and $Action -eq 'usb-revoke') 'revocar la reserva correcta'
        $calls.Add($Action)
        if ($pending) { throw 'pendiente' }
    }
    function Unregister-ScheduledTask($TaskPath, $TaskName, $Confirm) {
        Assert-True ($TaskPath -eq '\' -and $TaskName -eq 'fixture' -and !$Confirm) 'retirar solo la tarea propia'
        $calls.Add('remove')
        if ($fail) { throw 'fallo temporal' }
    }
    $pending = $true
    Assert-Blocked { Revoke-TrustedUsb 'Distro' 'fixture' } 'pendiente'
    $pending = $false
    $fail = $true
    Assert-Blocked { Revoke-TrustedUsb 'Distro' 'fixture' } 'fallo temporal'
    $fail = $false
    Revoke-TrustedUsb 'Distro' 'fixture'
    Assert-True (($calls -join ',') -ceq 'usb-revoke,usb-revoke,remove,usb-revoke,remove') 'reintentar retirada parcial'
}
