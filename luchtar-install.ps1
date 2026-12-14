# Windows PowerShell 5.1 or PowerShell 7. No Git or Linux interop required.
[CmdletBinding()]
param([Parameter(Position=0)][string]$Distribution, [switch]$Reparar)
$script:Repo = 'https://api.github.com/repos/codefusion-repo/project-os-v3'
$ErrorActionPreference = 'Stop'

function Get-WslText([string[]]$Arguments) {
    $encoding, $utf8 = [Console]::OutputEncoding, $env:WSL_UTF8
    try {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $env:WSL_UTF8 = '1'
        $output = & $script:Wsl @Arguments
    } finally {
        [Console]::OutputEncoding = $encoding
        $env:WSL_UTF8 = $utf8
    }
    if ($LASTEXITCODE -ne 0) { throw "Fallo de wsl $Arguments. Comprueba WSL2 y reinicia Windows si esta pendiente." }
    return (($output -join [Environment]::NewLine).Replace([string][char]0, '').Trim())
}

function Initialize-Wsl {
    try { $version = Get-WslText @('--version') } catch {
        if ((Read-Host 'Habilitar WSL2 en Windows [s/N]') -ne 's') { throw 'WSL pendiente.' }
        Write-Host 'Se instalara WSL sin distribuciones mediante Windows.'
        $process = Start-Process -FilePath $script:Wsl -ArgumentList '--install','--no-distribution' -Verb RunAs -Wait -PassThru
        if ($process.ExitCode -in 3010,1641) { throw 'Reinicia Windows y repite el mismo comando.' }
        if ($process.ExitCode) { throw 'WSL no instalado. Revisa la virtualizacion y las caracteristicas de Windows.' }
        $version = Get-WslText @('--version')
    }
    if ($version -notmatch '(\d+\.\d+\.\d+(?:\.\d+)?)') { throw 'Version de WSL indeterminada. Comprueba wsl --version.' }
    $release = [version]$Matches[1]
    $build = [Environment]::OSVersion.Version.Build
    return @{
        Named = $release -ge [version]'2.4.10'
        Windows11 = $build -ge 22000
        Network = $build -ge 22621 -and $release -ge [version]'2.0.0'
        Modern = $build -ge 22000 -and $release -ge [version]'2.0.0'
    }
}

function Get-HostLimits {
    $computer = Get-CimInstance Win32_ComputerSystem
    $ram = [double]$computer.TotalPhysicalMemory / 1GB
    $cpu = [double]$computer.NumberOfLogicalProcessors
    if (-not ($ram -ge 2 -and $ram -lt [double]::PositiveInfinity -and
               $cpu -ge 1 -and $cpu -le [int]::MaxValue -and [Math]::Floor($cpu) -eq $cpu)) {
        throw 'No se pudo determinar RAM y CPU validas. No se escribio .wslconfig.'
    }
    return @{
        memory = "$([Math]::Floor($ram / 2))GB"
        processors = [string][Math]::Max(1.0, [Math]::Floor($cpu / 2))
        swap = "$([Math]::Min(8.0, [Math]::Ceiling($ram / 4)))GB"
    }
}

function New-WslConfig($Support) {
    $limits = Get-HostLimits
    $lines = @('[wsl2]', "memory=$($limits.memory)", "processors=$($limits.processors)", "swap=$($limits.swap)")
    # Older systems only have native NAT. Do not emit unknown keys.
    if ($Support.Network) { $lines += 'networkingMode=mirrored','firewall=true','dnsTunneling=true' }
    if ($Support.Modern) { $lines += 'autoProxy=true' }
    if ($Support.Windows11) { $lines += 'vmIdleTimeout=3600000' }
    if ($Support.Modern) { $lines += '','[experimental]','autoMemoryReclaim=gradual' }
    return ($lines -join [Environment]::NewLine) + [Environment]::NewLine
}

function Get-WslBytes([string]$Size) {
    # Microsoft/WSL src/shared/inc/stringshared.h, ParseMemorySize.
    # Check the UInt64 bound before shifting. Never round through Double.
    if ($Size -cmatch '^"([^"]*)"$') { $Size = $Matches[1] }
    if ($Size -cnotmatch '^(0|\+?0*[1-9][0-9]*)([KMGT]?)B?$') { return $null }
    $shift = @{ '' = 0; K = 10; M = 20; G = 30; T = 40 }[$Matches[2]]
    [uint64]$number = 0
    if (![uint64]::TryParse($Matches[1], [ref]$number) -or
        $number -gt ([uint64]::MaxValue -shr $shift)) { return $null }
    return $number -shl $shift
}

function Get-KiB([string]$Size, [switch]$Memory) {
    if (!$Size) { return '-' }
    $bytes = Get-WslBytes $Size
    if ($null -eq $bytes) { throw 'Tamano WSL invalido.' }
    # WslCoreConfig treats zero RAM as automatic and clamps positive RAM to at least 256 MiB.
    if ($Memory -and $bytes -eq 0) { return '-' }
    if ($Memory -and $bytes -lt 256MB) { return (256MB -shr 10) }
    return $bytes -shr 10
}

function Get-WslPlan([string]$Text, $Support, [switch]$UseNat) {
    # WSL's text reader normalizes CRLF, but a bare CR can be swallowed by
    # a comment. Never interpret that file as independent physical lines.
    if ($Text -cmatch '\r(?!\n)') { throw 'Fin de linea ambiguo en .wslconfig. Revisa el archivo.' }
    $lines = [regex]::Split($Text, '(?<=\n)')
    $section = ''
    $values = @{}
    $changes = @()
    $continued = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i]
        $managed = $line.ToLowerInvariant() -cmatch '^[ \t]*(?:\[|(?:networkingmode|firewall|memory|processors|swap)[ \t]*=)'
        # Track potential continuations across the original physical lines.
        # A # is a standalone comment only outside such a chain. Reject a
        # chain that can consume a section or managed setting; do not parse
        # arbitrary WSL values or guess their quoting context.
        if ($continued -and $managed) { throw 'Continuacion ambigua en .wslconfig. Revisa el archivo.' }
        $continued = ($continued -or $line -cnotmatch '^[ \t]*#') -and
            $line -cmatch '(?<!\\)(?:\\\\)*\\\r?\n\z'
        if (!$managed) { continue }
        if ($line -match '^[ \t]*\[') {
            if ($line -cnotmatch '^[ \t]*\[([A-Za-z][A-Za-z0-9]*)\][ \t]*(?:#.*)?[\r\n]*\z') {
                throw 'Seccion ambigua en .wslconfig. Revisa el archivo.'
            }
            $section = $Matches[1].ToLowerInvariant()
            # A valid section header cannot continue into the next line.
            $continued = $false
            continue
        }
        if ($section -cnotin 'wsl2','experimental' -or
            $line -cnotmatch '^([ \t]*([A-Za-z0-9]+)[ \t]*=[ \t]*)([^#;\r\n]*?)([ \t]*(?:[#;].*)?[\r\n]*)\z') { continue }
        $prefix, $key, $value, $suffix = $Matches[1], $Matches[2].ToLowerInvariant(), $Matches[3], $Matches[4]
        if ($key -ceq 'networkingmode') { $key = 'networkingMode' }
        # WslCoreConfig shares each network key across both sections.
        if ($key -cin 'firewall','networkingMode') {
            if ($suffix -match '^[ \t]*;' -or $value -cnotmatch '^[A-Za-z0-9]*(?:"[A-Za-z0-9]*"[A-Za-z0-9]*)*$') {
                throw "Valor ambiguo de $key en .wslconfig. Revisa el archivo."
            }
            $value = $value.Replace('"', '').ToLowerInvariant()
            # The restricted value grammar proves a trailing # is a comment.
            $continued = $false
        } elseif ($section -cne 'wsl2') { continue }
        if ($values.ContainsKey($key)) { throw "Clave duplicada en .wslconfig: $key. Revisa el archivo." }
        $wanted = $value
        if ($key -ceq 'networkingMode' -and !$Support.Network) {
            if ($value -cne 'nat') {
                $changes += 'comentar networkingMode para usar NAT nativo'
                $lines[$i] = '# ' + $line
            }
            $values[$key] = $null
            continue
        }
        switch -CaseSensitive ($key) {
            firewall {
                if ($value -cnotin 'true','1') {
                    if ($value -cnotin 'false','0') { throw 'Valor ambiguo de firewall en .wslconfig.' }
                    if (-not $Support.Network) { throw 'Revisa firewall y compatibilidad de Windows antes de continuar.' }
                    $wanted = 'true'
                }
            }
            networkingMode {
                if ($value -ceq 'mirrored' -and $UseNat -or
                    $value -cnotin 'nat','mirrored','virtioproxy','consomme','bridged') { $wanted = 'nat' }
            }
            processors {
                if ($value -notmatch '^[1-9]\d*$' -or [double]$value -gt [int]::MaxValue) {
                    $wanted = (Get-HostLimits).processors
                }
            }
            default {
                $bytes = Get-WslBytes $value
                # WslCoreVm adds a page to the swap VHD. Avoid wrapping or
                # passing a positive size to Linux as zero (disabled swap).
                if ($null -eq $bytes -or ($key -ceq 'swap' -and $bytes -gt 0 -and
                    ($bytes -lt 1KB -or $bytes -gt ([uint64]::MaxValue - [uint64]4KB)))) {
                    $wanted = (Get-HostLimits)[$key]
                }
            }
        }
        if ($wanted -ne $value) {
            $changes += "$key=$wanted"
            $lines[$i] = $prefix + $wanted + $suffix
        }
        $values[$key] = $wanted
    }
    return @{ Text = $lines -join ''; Changes = $changes; Values = $values }
}

function Set-WslPolicy($Path, $Support, [switch]$UseNat, [switch]$CreateLuchtar, [switch]$EmptyHost) {
    $prepare = 'Crear Ubuntu 24.04 WSL2 Luchtar, preparar projectos sin sudo, instalar dependencias base via APT, aplicar aislamiento y systemd, instalar Luchtar oficial y reiniciar solo la nueva distribucion'
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    $exists = Test-Path -LiteralPath $Path
    if ($exists) {
        $item = Get-Item -Force -LiteralPath $Path
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint -or $item.PSIsContainer) {
            throw 'Se conserva la ruta .wslconfig enlazada o no regular.'
        }
        $bytes = [IO.File]::ReadAllBytes($Path)
        $original = $utf8.GetString($bytes)
        $bom = if ($original.StartsWith([string][char]0xFEFF, [StringComparison]::Ordinal)) { [string][char]0xFEFF } else { '' }
        $original = $original.Substring($bom.Length)
        if ($original.Contains([string][char]0)) { throw 'Revisa la codificacion de .wslconfig. Se conserva.' }
    } else {
        $bom = ''
        $original = New-WslConfig $Support
    }
    $plan = Get-WslPlan $original $Support -UseNat:$UseNat
    $change = !$exists -or $plan.Changes.Count -gt 0
    if (!$change -and !$CreateLuchtar) { return $plan.Values }
    $tmp = "$Path.$([guid]::NewGuid())"
    if ($change) {
        if ($exists) {
            $backup = "$tmp.bak"
            Write-Host "Correcciones para TODAS las distribuciones WSL2: $($plan.Changes -join ', '). Copia: $backup"
        } else {
            Write-Host "Nueva .wslconfig para todas las distribuciones WSL2:"
            Write-Host $plan.Text
        }
        if (!$EmptyHost) {
            Write-Host 'Guarda el trabajo de todas las cargas WSL. Si la VM sigue activa, cierrala con wsl --shutdown antes de confirmar (desde otra consola).'
        }
    }
    if ($CreateLuchtar) {
        if ($change -or $EmptyHost) { $prepare += ', aplicar la configuracion global de WSL' }
        if ($EmptyHost) { Write-Host 'El alta cierra WSL. Guarda cualquier trabajo en WSL antes de continuar.' }
        if ((Read-Host "$prepare [s/N]") -ne 's') { throw 'Preparacion cancelada. Configuracion original intacta.' }
    } elseif ($exists) {
        if ((Read-Host 'Aplicar cambios globales [s/N]') -ne 's') { throw 'Correccion pendiente. Archivo original intacto.' }
    } elseif ((Read-Host 'Crear archivo global [s/N]') -ne 's') {
        throw 'Configuracion global pendiente.'
    }
    if ($EmptyHost) {
        # --terminate/--unregister do not guarantee that the shared VM stopped.
        # This global operation belongs only to the consented empty-host plan.
        if ((Get-WslText @('--list','--all','--quiet')) -or (Get-WslText @('--list','--running','--quiet'))) {
            throw 'Cambio el inventario WSL. No se cerro la VM ni se cambio la configuracion. Repite luchtar.'
        }
        & $script:Wsl --shutdown
        if ($LASTEXITCODE) { throw 'No se pudo cerrar la VM WSL. No se creo Ubuntu ni se cambio la configuracion.' }
        if ((Get-WslText @('--list','--all','--quiet')) -or (Get-WslText @('--list','--running','--quiet'))) {
            throw 'Cambio el inventario WSL. No se creo Ubuntu ni se cambio la configuracion. Repite luchtar.'
        }
    } elseif ($change -and ((Get-WslText @('--list','--running','--quiet')) -or
        (Get-Process -Name vmmemWSL -ErrorAction SilentlyContinue))) {
        throw 'Configuracion global pendiente. Guarda el trabajo, cierra WSL y repite. Archivo original intacto.'
    }
    if (!$change) { return $plan.Values }
    try {
        [IO.File]::WriteAllText($tmp, ($bom + $plan.Text), $utf8)
        if ($exists) {
            if ([Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)) -cne [Convert]::ToBase64String($bytes)) {
                throw 'El archivo cambio. Repite la entrada.'
            }
            [IO.File]::Replace($tmp, $Path, $backup)
        } else {
            [IO.File]::Move($tmp, $Path)
        }
    } finally { [IO.File]::Delete($tmp) }
    return $plan.Values
}

function Assert-HostPolicy {
    if (![Environment]::Is64BitProcess -or $PSVersionTable.PSVersion -lt [version]'5.1' -or
        $ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage' -or
        (Get-ExecutionPolicy) -eq 'Bypass') {
        throw 'Se requiere PowerShell de 64 bits con una politica compatible con el script oficial.'
    }
}

function Assert-Name([string]$Name) {
    if (!$Name -or $Name -ne $Name.Trim() -or $Name -match '^-|[\p{Cc}\p{Cf}"\\/]') {
        throw 'Nombre de distribucion invalido.'
    }
}

function Assert-Wsl2($Name) {
    $escaped = [regex]::Escape($Name)
    if ((Get-WslText @('--list','--verbose')) -notmatch "(?m)^\s*\*?\s*$escaped\s+\S+\s+2\s*$") {
        throw "No se confirmo $Name en WSL2. Revisa el destino, sin eliminarlo."
    }
}

function New-Luchtar {
    if (!$script:Support.Named) {
        throw 'Actualiza WSL para instalar Ubuntu 24.04 con nombre Luchtar.'
    }
    # Do not run a pre-existing cloud-init recipe on the new instance.
    foreach ($recipe in 'luchtar','ubuntu-24.04','ubuntu-all','default') {
        if (Test-Path -LiteralPath (Join-Path $env:USERPROFILE ".cloud-init\$recipe.user-data")) {
            throw 'Configuracion cloud-init existente. Revisa el alta de Ubuntu antes de continuar.'
        }
    }
    & $script:Wsl --install Ubuntu-24.04 --name Luchtar --version 2 --no-launch
    if ($LASTEXITCODE) { throw 'No se confirmo el alta. Revisa WSL2 y repite tras reiniciar Windows si se solicita.' }
    Assert-Wsl2 'Luchtar'
}

function Test-Luchtar($Name) {
    # The expected bytes were derived at official registration, not hardcoded.
    if ($script:AdministrativeDigest -cnotmatch '^[0-9a-f]{64}$') { throw 'Repite el registro oficial de Luchtar.' }
    $probe = '/usr/bin/grep -qx ID=ubuntu /etc/os-release && /usr/bin/grep -Pqx ''VERSION_ID=\x2224[.]04\x22'' /etc/os-release || exit 2; ' +
             'entry=/usr/local/sbin/luchtar; test $(/usr/bin/id -u) -ne 0 && test -x $entry && test -d ~/.local/share/luchtar/.git && ' +
             '(test ! -e ~/.local/share/luchtar/.git/project-os-ui-pending || (test -x ~/.local/bin/luchtar || test -x ~/.local/bin/project-os)) && ' +
             '/usr/bin/tail -n 1 $entry | /usr/bin/grep -Eq ''^# Luchtar SHA256 [0-9a-f]{64}$'' && ' +
             '/usr/bin/head -n -1 $entry | /usr/bin/sha256sum | /usr/bin/grep -q ^' + $script:AdministrativeDigest
    & $script:Wsl --distribution $Name --cd / --exec /bin/sh -c $probe
    if ($LASTEXITCODE -notin 0,1) { throw "No se confirmo Ubuntu 24.04 en $Name. Se conserva el destino." }
    return $LASTEXITCODE -eq 0
}

function Get-DefaultUid($Name) {
    $uid = Get-WslText @('--distribution',$Name,'--cd','/','--exec','/usr/bin/id','-u')
    if ($uid -notmatch '^[0-9]+$') { throw 'UID predeterminado indeterminado.' }
    return $uid
}

function Start-Ubuntu($Name, $Payload, $Values, $Path, $Initial, $Sha) {
    if ($Sha -cnotmatch '^[0-9a-f]{40}$' -or $script:AdministrativeDigest -cnotmatch '^[0-9a-f]{64}$') {
        throw 'Revision administrativa no acreditada. Repite el registro oficial.'
    }
    $mode = if ($Values.networkingMode -in 'nat','mirrored') { $Values.networkingMode.ToLowerInvariant() } else { '-' }
    $cpu = if ($Values.processors) { $Values.processors } else { '-' }
    $prepare = 'set -eu; umask 077; d=$(mktemp -d /run/luchtar.XXXXXXXX); trap ''rm -f $d/start; rmdir $d'' EXIT; printf %s $1 | base64 -d >$d/start; shift; /bin/sh $d/start $@'
    $params = @('--distribution',$Name,'--user','root','--cd','/','--exec',
                '/usr/bin/env','-i','PATH=/usr/sbin:/usr/bin:/sbin:/bin','HOME=/root','/bin/sh','-c',
                $prepare,'sh',$Payload,$mode,(Get-KiB $Values.memory -Memory),$cpu,(Get-KiB $Values.swap),
                "$($Sha):$($script:AdministrativeDigest)")
    if ($Initial -eq 'existing') { $Initial = Get-DefaultUid $Name }
    & $script:Wsl @params $Initial
    if ($LASTEXITCODE -eq 75) {
        if ($Initial -ne 'new-approved' -and (Read-Host "Espera a que terminen los Jobs y guarda el trabajo. Terminar solo $Name y reanudar [s/N]") -ne 's') {
            throw "Reinicio de $Name pendiente. Cuando sea seguro, termina la distribucion y repite luchtar."
        }
        Write-Host "Reiniciando solo $Name para aplicar la preparacion."
        & $script:Wsl --terminate $Name
        if ($LASTEXITCODE) { throw "No se pudo terminar $Name." }
        $uid = Get-DefaultUid $Name
        if ($Initial -eq 'new-approved') {
            if ($uid -ne '1000') { throw 'No se confirmo la cuenta inicial. Repite la preparacion.' }
            $uid = 'approved:1000'
        }
        & $script:Wsl @params $uid
    }
    if ($LASTEXITCODE -eq 76 -and $mode -eq 'mirrored') {
        $null = Set-WslPolicy $Path $script:Support -UseNat
        throw 'Comprueba la red NAT tras reiniciar la VM WSL y repite la entrada.'
    }
    if ($LASTEXITCODE) { throw 'Preparacion pendiente. Revisa el diagnostico de Ubuntu antes de repetir.' }
}

function Get-OfficialFile($Sha, $File) {
    $entry = Invoke-RestMethod "$script:Repo/contents/${File}?ref=$Sha" -MaximumRedirection 0
    if ($entry.type -ne 'file' -or $entry.encoding -ne 'base64' -or !$entry.content) {
        throw "No se confirmo $File en el repositorio oficial."
    }
    return $entry.content -replace '\s',''
}

function Get-MainRevision {
    $sha = (Invoke-RestMethod "$script:Repo/git/ref/heads/main" -MaximumRedirection 0).object.sha
    if ($sha -cnotmatch '^[0-9a-f]{40}
    if ($LocalBytes -cne (Get-OfficialFile $sha 'luchtar-install.ps1')) {
        throw 'Repite el registro con luchtar-install.ps1 del main oficial. Conserva el comando anterior.'
    }
    return $sha
}

function Get-Sha256([byte[]]$Bytes) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($algorithm.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}

function Get-AdministrativeDigest($Sha) {
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    $code = $utf8.GetString([Convert]::FromBase64String((Get-OfficialFile $Sha 'tools/wsl.py')))
    $policy = Get-OfficialFile $Sha 'local-bridge/src/project_os_bridge/distribution.py'
    $null = [Convert]::FromBase64String($policy)
    $newline = $code.IndexOf([char]10)
    if ($newline -lt 0) { throw 'Fuente administrativa invalida.' }
    $data = $code.Substring(0, $newline + 1) + 'POLICY = __import__("base64").b64decode("' +
            $policy + '")' + [char]10 + $code.Substring($newline + 1) + [char]10
    return Get-Sha256 ($utf8.GetBytes($data))
}

function Read-AdministrativeDigest($Target) {
    $receipt = Join-Path (Split-Path -Parent $Target) 'administrative.sha256'
    if (!(Test-Path -LiteralPath $receipt)) { throw 'Falta la evidencia administrativa. Repite el registro oficial.' }
    $item = Get-Item -Force -LiteralPath $receipt
    if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        $item.Length -ne 129) { throw 'Evidencia administrativa ajena. Se conserva.' }
    $value = [IO.File]::ReadAllText($receipt)
    if ($value -cnotmatch '^([0-9a-f]{64}):([0-9a-f]{64})$') { throw 'Evidencia administrativa invalida. Repite el registro oficial.' }
    $launcherHash = $Matches[1]
    $digest = $Matches[2]
    if ($launcherHash -cne (Get-Sha256 ([IO.File]::ReadAllBytes($Target)))) {
        throw 'La evidencia corresponde a otro launcher. Repite el registro oficial.'
    }
    return $digest
}

# Only official integrated bytes can be replaced; no list of prior versions.
function Assert-PreviousLauncher($Bytes, $Sha) {
    $repoName = $script:Repo.Substring('https://api.github.com/repos/'.Length)
    for ($page = 1; ; $page++) {
        $url = "$script:Repo/actions/workflows/selector-ci.yml/runs?event=push&branch=main&status=success&per_page=100&page=$page"
        $runs = @((Invoke-RestMethod $url -MaximumRedirection 0).workflow_runs)
        foreach ($run in $runs) {
            $revision = $run.head_sha
            if ($revision -cnotmatch '^[0-9a-f]{40}$' -or $revision -ceq $Sha -or
                $run.head_repository.full_name -cne $repoName -or $run.event -cne 'push' -or
                $run.head_branch -cne 'main' -or $run.status -cne 'completed' -or
                $run.conclusion -cne 'success') { continue }
            if ($Bytes -ceq (Get-OfficialFile $revision 'luchtar-install.ps1')) { return }
        }
        if ($runs.Count -lt 100) { break }
    }
    throw 'No se acredito el archivo existente. Se conserva. Revisa su procedencia y el historial de main.'
}

function Assert-Resolution($Target, [switch]$Optional) {
    $commands = @(Get-Command luchtar -All -ErrorAction SilentlyContinue)
    if (!$commands.Count -and $Optional) { return }
    if ($commands.Count -ne 1 -or $commands[0].CommandType -ne 'ExternalScript' -or $commands[0].Path -ne $Target) {
        throw 'Conflicto de comando o PATH. Revisa Get-Command luchtar -All antes de continuar.'
    }
}

function Register-Luchtar($Source, $Target, $Key) {
    $dir = Split-Path -Parent $Target
    if ($dir -match '[;%]') { throw 'Ruta incompatible con PATH.' }
    $raw = $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $kind = if ($null -eq $raw) { 'ExpandString' } else { $Key.GetValueKind('Path') }
    if ($kind -notin 'String','ExpandString') { throw 'Tipo de PATH incompatible.' }
    $user = if ($kind -eq 'ExpandString') { [Environment]::ExpandEnvironmentVariables([string]$raw) } else { $raw }
    $next = if (!$raw) { $dir } elseif ($dir -in ($user -split ';')) { $raw } else { "$raw;$dir" }
    $previous = $env:PATH
    $separator = [IO.Path]::PathSeparator
    try {
        # Also check persistent paths that may be missing from this process.
        $env:PATH = (@($previous, [Environment]::GetEnvironmentVariable('Path','Machine'), $user) |
            Where-Object { $_ }) -join $separator
        Assert-Resolution $Target -Optional
    } finally { $env:PATH = $previous }
    if ((Get-Item -Force -LiteralPath $Source).LinkType) { throw 'Descarga enlazada. Usa una carpeta privada vacia.' }
    $current = [Convert]::ToBase64String([IO.File]::ReadAllBytes($Source))
    $sha = Get-OfficialMain $current
    if (Test-Path -LiteralPath $dir) {
        $item = Get-Item -LiteralPath $dir -Force
        if (!$item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
            @(Get-ChildItem -Force -LiteralPath $dir | Where-Object {
                $_.Name -notin 'luchtar.ps1','distribution.txt','administrative.sha256' -or $_.PSIsContainer -or $_.LinkType -or
                $_.Attributes -band [IO.FileAttributes]::ReparsePoint
            }).Count) { throw 'Directorio ajeno o enlazado. Se conserva.' }
    }
    $receipt = Join-Path $dir 'administrative.sha256'
    $oldReceipt = if (Test-Path -LiteralPath $receipt) { [IO.File]::ReadAllText($receipt) }
    $digest = Get-AdministrativeDigest $sha
    $record = (Get-Sha256 ([Convert]::FromBase64String($current))) + ':' + $digest
    $old = if (Test-Path -LiteralPath $Target) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) }
    $changes = @()
    if ($null -eq $old) { $changes += "crear $Target" }
    elseif ($old -cne $current) {
        Assert-PreviousLauncher $old $sha
        $backup = "$dir.$([guid]::NewGuid()).bak"
        $changes += "renovar $Target (copia: $backup)"
    }
    if ($oldReceipt -cne $record) { $changes += 'registrar la fuente administrativa oficial' }
    if ($raw -cne $next) { $changes += "agregar $dir al PATH de usuario" }
    if ($changes.Count -and (Read-Host "main $sha. $($changes -join ', ') [s/N]") -ne 's') {
        throw 'Registro cancelado. Repite el registro cuando quieras continuar.'
    }
    if ($old -cne $current) {
        $null = [IO.Directory]::CreateDirectory($dir)
        # Keep temporary and backup files off PATH. Copy also preserves Internet zone metadata.
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        [IO.File]::Copy($Source, $tmp, $false)
        try {
            $staged = [Convert]::ToBase64String([IO.File]::ReadAllBytes($tmp))
            if ($staged -cne $current) { throw 'Cambio el archivo descargado. Repite el registro.' }
            if ((Get-MainRevision) -cne $sha) { throw 'Cambio main. Repite el registro.' }
            if ($null -eq $old) {
                [IO.File]::Move($tmp, $Target)
            } else {
                if ((Get-Item -Force -LiteralPath $Target).LinkType -or
                    [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) -cne $old) {
                    throw 'Cambio el archivo registrado. Revisa el destino y repite el registro.'
                }
                [IO.File]::Replace($tmp, $Target, $backup)
            }
        } finally { [IO.File]::Delete($tmp) }
    }
    if ($oldReceipt -cne $record) {
        # If the launcher was replaced, the staged bytes already passed this check.
        if ($old -ceq $current -and ((Get-MainRevision) -cne $sha -or
            [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) -cne $current)) {
            throw 'Cambio main o el archivo registrado. Repite el registro.'
        }
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        try {
            [IO.File]::WriteAllText($tmp, $record, [Text.UTF8Encoding]::new($false))
            if ($null -eq $oldReceipt) {
                [IO.File]::Move($tmp, $receipt)
            } else {
                $item = Get-Item -Force -LiteralPath $receipt
                if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
                    [IO.File]::ReadAllText($receipt) -cne $oldReceipt) {
                    throw 'Cambio la evidencia administrativa. Se conserva.'
                }
                [IO.File]::Replace($tmp, $receipt, "$tmp.bak")
            }
        } finally { [IO.File]::Delete($tmp); [IO.File]::Delete("$tmp.bak") }
    }
    try {
        if ($dir -notin ($previous -split $separator)) { $env:PATH = "$previous$separator$dir" }
        Assert-Resolution $Target
        if ($raw -cne $next) {
            if ($raw -cne $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)) {
                throw 'Cambio el PATH de usuario. Repite el registro.'
            }
            $Key.SetValue('Path', $next, $kind)
        }
    } catch {
        $env:PATH = $previous
        throw
    }
}

function Start-Luchtar($Name, $Selection) {
    $script:Support = Initialize-Wsl
    $names = (Get-WslText @('--list','--all','--quiet')) -split '\r?\n'
    if (Test-Path -LiteralPath $Selection) {
        $file = Get-Item -LiteralPath $Selection -Force
        if ($file.PSIsContainer -or $file.LinkType -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Seleccion enlazada o no regular. Se conserva.'
        }
        $saved = [IO.File]::ReadAllText($Selection)
    } else { $saved = $null }
    $explicit = [bool]$Name
    if (!$Name) {
        if ($saved) { $Name = $saved }
        elseif (!@($names | Where-Object { $_ }).Count) { $Name = 'Luchtar' }
        else {
            Write-Host "Distribuciones existentes: $($names -join ', ')"
            $Name = Read-Host 'Nombre de Ubuntu dedicada y de confianza [Luchtar]'
            if (!$Name) { $Name = 'Luchtar' }
        }
    }
    Assert-Name $Name
    $create = $Name -notin $names
    if ($create -and ($Name -ne 'Luchtar' -or ($saved -eq $Name -and !$explicit))) {
        throw "No se encontro $Name. Revisa el nombre o elige otro destino existente con luchtar."
    }
    if (!$create) { Assert-Wsl2 $Name }
    $path = Join-Path $env:USERPROFILE '.wslconfig'
    $emptyHost = $create -and !@($names | Where-Object { $_ }).Count
    $values = $null
    $unknownGlobal = $false
    if (Test-Path -LiteralPath $path) {
        $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost
        if (!$emptyHost) {
            # On an already running VM, external edits may require a restart
            # even when the file is compatible. This is not the fresh-host gate.
            $modified = (Get-Item -Force -LiteralPath $path).LastWriteTimeUtc
            foreach ($vm in (Get-Process -Name vmmemWSL -ErrorAction SilentlyContinue)) {
                try { $started = $vm.StartTime } catch { $started = $null }
                if (!$started) { $unknownGlobal = $true }
                elseif ($modified -gt $started.ToUniversalTime()) {
                    throw 'Cambio global pendiente. Guarda el trabajo y reinicia la VM de WSL antes de repetir.'
                }
            }
        }
    }
    if (!$create -and (Test-Luchtar $Name)) {
        $retry = $false
        Open-Luchtar $Name $Selection $saved $false ([ref]$retry)
        if (!$retry) { return }
    }
    if ($unknownGlobal) {
        throw 'No se confirmo el estado de la VM WSL. Guarda el trabajo, cierra WSL y repite la preparacion.'
    }
    if ($null -eq $values) { $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost }
    if (!$create -and (Read-Host "Inspeccionar $Name como root desde Windows (Python 3.12 y certificados via APT si faltan) [s/N]") -ne 's') {
        throw 'Preparacion cancelada. Repite luchtar para continuar.'
    }
    $sha = Get-OfficialMain
    $payload = Get-OfficialFile $sha 'provision.sh'
    if ($payload -cnotmatch '^[A-Za-z0-9+/]+={0,2}$') { throw 'Entrada Ubuntu no disponible.' }
    $initial = 'existing'
    if ($create) {
        if ($emptyHost -and ((Get-WslText @('--list','--all','--quiet')) -or
            (Get-WslText @('--list','--running','--quiet')))) {
            throw 'Cambio el inventario WSL. No se creo Ubuntu. Repite luchtar.'
        }
        New-Luchtar
        $initial = 'new-approved'
    }
    Start-Ubuntu $Name $payload $values $path $initial $sha
    if (!(Test-Luchtar $Name)) { throw 'Revisa el usuario predeterminado y la instalacion.' }
    Open-Luchtar $Name $Selection $saved $true
}

# Neither the terminal nor its input queue can accept this dialog. Only a
# fresh mouse click on the Windows desktop can authorize a specific proposal.
function Confirm-Packages($Name, $Packages, $Version) {
    Add-Type -AssemblyName System.Windows.Forms
    $form = [Windows.Forms.Form]@{
        Text = 'Luchtar - Ubuntu'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Width = 480; Height = 205
    }
    try {
        $effect = if ($Packages -eq 'refresh') { 'Actualizar solo los indices APT' }
        elseif ($Version) { "$Packages = $Version (APT, con dependencias, sin actualizar indices)" }
        else { "Actualizar indices e instalar con APT los paquetes que falten y sus dependencias: $Packages" }
        $label = [Windows.Forms.Label]@{
            Left = 18; Top = 16; Width = 430; Height = 85; UseMnemonic = $false
            Text = "Ubuntu ($Name)`r`n`r`n$effect"
        }
        $cancel = [Windows.Forms.Button]@{Text='Cancelar'; Left=205; Top=110; Width=110; DialogResult='Cancel'}
        $approve = [Windows.Forms.Button]@{Text='Confirmar'; Left=325; Top=110; Width=110; TabStop=$false}
        $approve.Add_MouseClick({
            param($button, $eventArgs)
            if ($eventArgs.Button -eq [Windows.Forms.MouseButtons]::Left) { $button.FindForm().DialogResult = 'OK' }
        })
        $form.Controls.AddRange(@($label, $cancel, $approve))
        $form.AcceptButton = $cancel
        $form.CancelButton = $cancel
        return $form.ShowDialog() -eq [Windows.Forms.DialogResult]::OK
    } finally { $form.Dispose() }
}

function Start-IsolatedWsl($Name, $Packages) {
    # Fixed actions/packages and, for versioned APT, the validated candidate read
    # by Windows from system metadata. Never pass a TUI-provided string.
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $script:Wsl
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    # WSL can reject unnecessary literal quotes in ProcessStartInfo.Arguments.
    $argument = if ($Name -match '\s') { '"' + $Name + '"' } else { $Name }
    $info.Arguments = '--distribution ' + $argument + ' --cd / '
    if ($Packages) {
        $info.Arguments += '--user root --exec /usr/bin/env -i /usr/local/sbin/luchtar apt ' + $Packages
    } else {
        $info.RedirectStandardOutput = $true
        $info.Arguments += '--exec /usr/local/sbin/luchtar session'
    }
    return [Diagnostics.Process]::Start($info)
}

function Open-Luchtar([string]$Name, $Selection, $Saved, $Prepared, $Retry) {
    Assert-Name $Name
    $requests = @{41='git'; 42='gh'; 43='adb'; 44='unzip'; 45='gpg'; 46='unzip gpg';
                  50='refresh'; 51='upgrade git'; 52='upgrade gh'; 53='upgrade adb'; 54='refresh';
                  61='install git'; 62='install gh'; 63='install adb'}
    $session = Start-IsolatedWsl $Name
    try {
        $first = $session.StandardOutput.BaseStream.ReadByte()
        if ($first -ne 46) {
            $session.StandardInput.Close()
            # WSL errors can arrive on stdout in UTF-16LE. Retain the native
            # error identifier, not arbitrary subprocess output.
            $reason = 'Revisa la sesion y el aislamiento de Ubuntu. Usa luchtar -Reparar para revalidar la preparacion.'
            if ($first -ge 0) {
                $output = [IO.MemoryStream]::new()
                try {
                    $output.WriteByte([byte]$first)
                    $session.StandardOutput.BaseStream.CopyTo($output)
                    $bytes = $output.ToArray()
                } finally { $output.Dispose() }
                $encoding = if ($bytes.Length -gt 1 -and $bytes[1] -eq 0) { [Text.Encoding]::Unicode } else { [Text.Encoding]::UTF8 }
                if ($encoding.GetString($bytes) -match 'Wsl/[A-Za-z0-9_/-]+') { $reason += " ($($Matches[0]))" }
            }
            if ($Reparar -and $Retry) {
                Write-Warning $reason
                $Retry.Value = $true
                return
            }
            throw $reason
        }
        if ($Selection -and $Name -ne $Saved) { [IO.File]::WriteAllText($Selection, $Name) }
        $menu = if ($Reparar) { 'repair' } elseif ($Prepared) { 'installed' } else { 'home' }
        while (!$session.HasExited) {
            & $script:Wsl --distribution $Name --cd '~' --exec /usr/local/sbin/luchtar open $menu
            $code = $LASTEXITCODE
            if (!$code) { return }
            if (!$requests.ContainsKey($code)) { throw 'No se pudo abrir Luchtar. Revisa la instalacion y usa luchtar -Reparar si corresponde.' }
            if ($session.HasExited) { break }
            $packages = $requests[$code]
            $menu = if ($code -eq 41 -and $menu -eq 'repair') { 'repair' } elseif ($code -in 41,42,50,51,52,61,62) { 'Git y GitHub' } elseif ($code -in 43,53,54,63) { 'ADB' } else { 'AWS CLI v2' }
            $version = $null
            if ($code -in 51,52,53,61,62,63) {
                try {
                    # Read only from the selected distro, using fixed system binaries
                    # and no inherited APT configuration or user-supplied strings.
                    $package = ($packages -split ' ')[1]
                    $policy = Get-WslText @('--distribution',$Name,'--cd','/','--exec',
                        '/usr/bin/env','-i','LC_ALL=C','/usr/bin/apt-cache','policy',$package)
                    $matches = [regex]::Matches($policy, '(?m)^  Candidate: ([0-9][a-zA-Z0-9.+:~-]{0,255})\r?$')
                    if ($matches.Count -ne 1) { throw 'Candidata APT no confirmada.' }
                    $version = $matches[0].Groups[1].Value
                } catch {
                    Write-Warning 'Candidata APT no confirmada. Actualiza los indices y vuelve a consultar.'
                    continue
                }
            }
            if (!(Confirm-Packages $Name $packages $version)) {
                if ($code -eq 41) { throw 'Git es necesario para abrir Luchtar.' }
                continue
            }
            if ($session.HasExited) { break }
            if ($version) { $packages += ' ' + $version }
            $apt = Start-IsolatedWsl $Name $packages
            try {
                $apt.StandardInput.Close()
                $apt.WaitForExit()
                if ($apt.ExitCode) {
                    if ($code -eq 41) { throw 'No se pudo reparar Git.' }
                    Write-Warning 'Instalacion pendiente. Revisa APT y vuelve a Configurar.'
                }
            } finally { $apt.Dispose() }
        }
        throw 'Se perdio la sesion de Ubuntu.'
    } finally {
        $session.StandardInput.Close()
        $session.WaitForExit()
        $session.Dispose()
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $script:Wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
        Assert-HostPolicy
        $dir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Luchtar'
        $target = Join-Path $dir 'luchtar.ps1'
        if ($PSCommandPath -ne $target) {
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
            try { Register-Luchtar $PSCommandPath $target $key } finally { $key.Dispose() }
            Write-Host 'Comando registrado. Ejecuta luchtar. Si otra consola no ve el cambio, vuelve a iniciar sesion en Windows.'
            exit 0
        }
        Assert-Resolution $target
        $script:AdministrativeDigest = Read-AdministrativeDigest $target
        Start-Luchtar $Distribution (Join-Path $dir 'distribution.txt')
        exit 0
    } catch {
        $response = $_.Exception.Response
        if ($response -and [int]$response.StatusCode -in 403,429) {
            $headers = $response.Headers
            $remaining = $reset = $retry = $null
            if ($headers -is [System.Net.WebHeaderCollection]) {
                $remaining = $headers['X-RateLimit-Remaining']
                $reset = $headers['X-RateLimit-Reset']
                $retry = $headers['Retry-After']
            } else {
                foreach ($header in $headers) {
                    switch ($header.Key) {
                        'X-RateLimit-Remaining' { $remaining = @($header.Value)[0] }
                        'X-RateLimit-Reset' { $reset = @($header.Value)[0] }
                        'Retry-After' { $retry = @($header.Value)[0] }
                    }
                }
            }
            if ($remaining -eq '0') {
                [Console]::Error.WriteLine('Cuota publica GitHub agotada. Conserva la instalacion y repite tras el restablecimiento.')
                if ($reset -match '^\d{1,10}
    }
}
) { throw 'No se confirmo main.' }
    return $sha
}

function Get-OfficialMain($LocalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($PSCommandPath))) {
    $sha = Get-MainRevision
    if ($LocalBytes -cne (Get-OfficialFile $sha 'luchtar-install.ps1')) {
        throw 'Repite el registro con luchtar-install.ps1 del main oficial. Conserva el comando anterior.'
    }
    return $sha
}

function Get-Sha256([byte[]]$Bytes) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($algorithm.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}

function Get-AdministrativeDigest($Sha) {
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    $code = $utf8.GetString([Convert]::FromBase64String((Get-OfficialFile $Sha 'tools/wsl.py')))
    $policy = Get-OfficialFile $Sha 'local-bridge/src/project_os_bridge/distribution.py'
    $null = [Convert]::FromBase64String($policy)
    $newline = $code.IndexOf([char]10)
    if ($newline -lt 0) { throw 'Fuente administrativa invalida.' }
    $data = $code.Substring(0, $newline + 1) + 'POLICY = __import__("base64").b64decode("' +
            $policy + '")' + [char]10 + $code.Substring($newline + 1) + [char]10
    return Get-Sha256 ($utf8.GetBytes($data))
}

function Read-AdministrativeDigest($Target) {
    $receipt = Join-Path (Split-Path -Parent $Target) 'administrative.sha256'
    if (!(Test-Path -LiteralPath $receipt)) { throw 'Falta la evidencia administrativa. Repite el registro oficial.' }
    $item = Get-Item -Force -LiteralPath $receipt
    if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        $item.Length -ne 129) { throw 'Evidencia administrativa ajena. Se conserva.' }
    $value = [IO.File]::ReadAllText($receipt)
    if ($value -cnotmatch '^([0-9a-f]{64}):([0-9a-f]{64})$') { throw 'Evidencia administrativa invalida. Repite el registro oficial.' }
    $launcherHash = $Matches[1]
    $digest = $Matches[2]
    if ($launcherHash -cne (Get-Sha256 ([IO.File]::ReadAllBytes($Target)))) {
        throw 'La evidencia corresponde a otro launcher. Repite el registro oficial.'
    }
    return $digest
}

# Only official integrated bytes can be replaced; no list of prior versions.
function Assert-PreviousLauncher($Bytes, $Sha) {
    $repoName = $script:Repo.Substring('https://api.github.com/repos/'.Length)
    for ($page = 1; ; $page++) {
        $url = "$script:Repo/actions/workflows/selector-ci.yml/runs?event=push&branch=main&status=success&per_page=100&page=$page"
        $runs = @((Invoke-RestMethod $url -MaximumRedirection 0).workflow_runs)
        foreach ($run in $runs) {
            $revision = $run.head_sha
            if ($revision -cnotmatch '^[0-9a-f]{40}$' -or $revision -ceq $Sha -or
                $run.head_repository.full_name -cne $repoName -or $run.event -cne 'push' -or
                $run.head_branch -cne 'main' -or $run.status -cne 'completed' -or
                $run.conclusion -cne 'success') { continue }
            if ($Bytes -ceq (Get-OfficialFile $revision 'luchtar-install.ps1')) { return }
        }
        if ($runs.Count -lt 100) { break }
    }
    throw 'No se acredito el archivo existente. Se conserva. Revisa su procedencia y el historial de main.'
}

function Assert-Resolution($Target, [switch]$Optional) {
    $commands = @(Get-Command luchtar -All -ErrorAction SilentlyContinue)
    if (!$commands.Count -and $Optional) { return }
    if ($commands.Count -ne 1 -or $commands[0].CommandType -ne 'ExternalScript' -or $commands[0].Path -ne $Target) {
        throw 'Conflicto de comando o PATH. Revisa Get-Command luchtar -All antes de continuar.'
    }
}

function Register-Luchtar($Source, $Target, $Key) {
    $dir = Split-Path -Parent $Target
    if ($dir -match '[;%]') { throw 'Ruta incompatible con PATH.' }
    $raw = $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $kind = if ($null -eq $raw) { 'ExpandString' } else { $Key.GetValueKind('Path') }
    if ($kind -notin 'String','ExpandString') { throw 'Tipo de PATH incompatible.' }
    $user = if ($kind -eq 'ExpandString') { [Environment]::ExpandEnvironmentVariables([string]$raw) } else { $raw }
    $next = if (!$raw) { $dir } elseif ($dir -in ($user -split ';')) { $raw } else { "$raw;$dir" }
    $previous = $env:PATH
    $separator = [IO.Path]::PathSeparator
    try {
        # Also check persistent paths that may be missing from this process.
        $env:PATH = (@($previous, [Environment]::GetEnvironmentVariable('Path','Machine'), $user) |
            Where-Object { $_ }) -join $separator
        Assert-Resolution $Target -Optional
    } finally { $env:PATH = $previous }
    if ((Get-Item -Force -LiteralPath $Source).LinkType) { throw 'Descarga enlazada. Usa una carpeta privada vacia.' }
    $current = [Convert]::ToBase64String([IO.File]::ReadAllBytes($Source))
    $sha = Get-OfficialMain $current
    if (Test-Path -LiteralPath $dir) {
        $item = Get-Item -LiteralPath $dir -Force
        if (!$item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
            @(Get-ChildItem -Force -LiteralPath $dir | Where-Object {
                $_.Name -notin 'luchtar.ps1','distribution.txt','administrative.sha256' -or $_.PSIsContainer -or $_.LinkType -or
                $_.Attributes -band [IO.FileAttributes]::ReparsePoint
            }).Count) { throw 'Directorio ajeno o enlazado. Se conserva.' }
    }
    $receipt = Join-Path $dir 'administrative.sha256'
    $oldReceipt = if (Test-Path -LiteralPath $receipt) { [IO.File]::ReadAllText($receipt) }
    $digest = Get-AdministrativeDigest $sha
    $record = (Get-Sha256 ([Convert]::FromBase64String($current))) + ':' + $digest
    $old = if (Test-Path -LiteralPath $Target) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) }
    $changes = @()
    if ($null -eq $old) { $changes += "crear $Target" }
    elseif ($old -cne $current) {
        Assert-PreviousLauncher $old $sha
        $backup = "$dir.$([guid]::NewGuid()).bak"
        $changes += "renovar $Target (copia: $backup)"
    }
    if ($oldReceipt -cne $record) { $changes += 'registrar la fuente administrativa oficial' }
    if ($raw -cne $next) { $changes += "agregar $dir al PATH de usuario" }
    if ($changes.Count -and (Read-Host "main $sha. $($changes -join ', ') [s/N]") -ne 's') {
        throw 'Registro cancelado. Repite el registro cuando quieras continuar.'
    }
    if ($old -cne $current) {
        $null = [IO.Directory]::CreateDirectory($dir)
        # Keep temporary and backup files off PATH. Copy also preserves Internet zone metadata.
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        [IO.File]::Copy($Source, $tmp, $false)
        try {
            $staged = [Convert]::ToBase64String([IO.File]::ReadAllBytes($tmp))
            if ((Get-OfficialMain $staged) -cne $sha) { throw 'Cambio main. Repite el registro.' }
            if ($null -eq $old) {
                [IO.File]::Move($tmp, $Target)
            } else {
                if ((Get-Item -Force -LiteralPath $Target).LinkType -or
                    [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) -cne $old) {
                    throw 'Cambio el archivo registrado. Revisa el destino y repite el registro.'
                }
                [IO.File]::Replace($tmp, $Target, $backup)
            }
        } finally { [IO.File]::Delete($tmp) }
    }
    if ($oldReceipt -cne $record) {
        # If the launcher was replaced, the staged bytes already passed this check.
        if ($old -ceq $current -and (Get-OfficialMain $current) -cne $sha) { throw 'Cambio main. Repite el registro.' }
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        try {
            [IO.File]::WriteAllText($tmp, $record, [Text.UTF8Encoding]::new($false))
            if ($null -eq $oldReceipt) {
                [IO.File]::Move($tmp, $receipt)
            } else {
                $item = Get-Item -Force -LiteralPath $receipt
                if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
                    [IO.File]::ReadAllText($receipt) -cne $oldReceipt) {
                    throw 'Cambio la evidencia administrativa. Se conserva.'
                }
                [IO.File]::Replace($tmp, $receipt, "$tmp.bak")
            }
        } finally { [IO.File]::Delete($tmp); [IO.File]::Delete("$tmp.bak") }
    }
    try {
        if ($dir -notin ($previous -split $separator)) { $env:PATH = "$previous$separator$dir" }
        Assert-Resolution $Target
        if ($raw -cne $next) {
            if ($raw -cne $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)) {
                throw 'Cambio el PATH de usuario. Repite el registro.'
            }
            $Key.SetValue('Path', $next, $kind)
        }
    } catch {
        $env:PATH = $previous
        throw
    }
}

function Start-Luchtar($Name, $Selection) {
    $script:Support = Initialize-Wsl
    $names = (Get-WslText @('--list','--all','--quiet')) -split '\r?\n'
    if (Test-Path -LiteralPath $Selection) {
        $file = Get-Item -LiteralPath $Selection -Force
        if ($file.PSIsContainer -or $file.LinkType -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Seleccion enlazada o no regular. Se conserva.'
        }
        $saved = [IO.File]::ReadAllText($Selection)
    } else { $saved = $null }
    $explicit = [bool]$Name
    if (!$Name) {
        if ($saved) { $Name = $saved }
        elseif (!@($names | Where-Object { $_ }).Count) { $Name = 'Luchtar' }
        else {
            Write-Host "Distribuciones existentes: $($names -join ', ')"
            $Name = Read-Host 'Nombre de Ubuntu dedicada y de confianza [Luchtar]'
            if (!$Name) { $Name = 'Luchtar' }
        }
    }
    Assert-Name $Name
    $create = $Name -notin $names
    if ($create -and ($Name -ne 'Luchtar' -or ($saved -eq $Name -and !$explicit))) {
        throw "No se encontro $Name. Revisa el nombre o elige otro destino existente con luchtar."
    }
    if (!$create) { Assert-Wsl2 $Name }
    $path = Join-Path $env:USERPROFILE '.wslconfig'
    $emptyHost = $create -and !@($names | Where-Object { $_ }).Count
    $values = $null
    $unknownGlobal = $false
    if (Test-Path -LiteralPath $path) {
        $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost
        if (!$emptyHost) {
            # On an already running VM, external edits may require a restart
            # even when the file is compatible. This is not the fresh-host gate.
            $modified = (Get-Item -Force -LiteralPath $path).LastWriteTimeUtc
            foreach ($vm in (Get-Process -Name vmmemWSL -ErrorAction SilentlyContinue)) {
                try { $started = $vm.StartTime } catch { $started = $null }
                if (!$started) { $unknownGlobal = $true }
                elseif ($modified -gt $started.ToUniversalTime()) {
                    throw 'Cambio global pendiente. Guarda el trabajo y reinicia la VM de WSL antes de repetir.'
                }
            }
        }
    }
    if (!$create -and (Test-Luchtar $Name)) {
        $retry = $false
        Open-Luchtar $Name $Selection $saved $false ([ref]$retry)
        if (!$retry) { return }
    }
    if ($unknownGlobal) {
        throw 'No se confirmo el estado de la VM WSL. Guarda el trabajo, cierra WSL y repite la preparacion.'
    }
    if ($null -eq $values) { $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost }
    if (!$create -and (Read-Host "Inspeccionar $Name como root desde Windows (Python 3.12 y certificados via APT si faltan) [s/N]") -ne 's') {
        throw 'Preparacion cancelada. Repite luchtar para continuar.'
    }
    $sha = Get-OfficialMain
    $payload = Get-OfficialFile $sha 'provision.sh'
    if ($payload -cnotmatch '^[A-Za-z0-9+/]+={0,2}$') { throw 'Entrada Ubuntu no disponible.' }
    $initial = 'existing'
    if ($create) {
        if ($emptyHost -and ((Get-WslText @('--list','--all','--quiet')) -or
            (Get-WslText @('--list','--running','--quiet')))) {
            throw 'Cambio el inventario WSL. No se creo Ubuntu. Repite luchtar.'
        }
        New-Luchtar
        $initial = 'new-approved'
    }
    Start-Ubuntu $Name $payload $values $path $initial $sha
    if (!(Test-Luchtar $Name)) { throw 'Revisa el usuario predeterminado y la instalacion.' }
    Open-Luchtar $Name $Selection $saved $true
}

# Neither the terminal nor its input queue can accept this dialog. Only a
# fresh mouse click on the Windows desktop can authorize a specific proposal.
function Confirm-Packages($Name, $Packages, $Version) {
    Add-Type -AssemblyName System.Windows.Forms
    $form = [Windows.Forms.Form]@{
        Text = 'Luchtar - Ubuntu'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Width = 480; Height = 205
    }
    try {
        $effect = if ($Packages -eq 'refresh') { 'Actualizar solo los indices APT' }
        elseif ($Version) { "$Packages = $Version (APT, con dependencias, sin actualizar indices)" }
        else { "Actualizar indices e instalar con APT los paquetes que falten y sus dependencias: $Packages" }
        $label = [Windows.Forms.Label]@{
            Left = 18; Top = 16; Width = 430; Height = 85; UseMnemonic = $false
            Text = "Ubuntu ($Name)`r`n`r`n$effect"
        }
        $cancel = [Windows.Forms.Button]@{Text='Cancelar'; Left=205; Top=110; Width=110; DialogResult='Cancel'}
        $approve = [Windows.Forms.Button]@{Text='Confirmar'; Left=325; Top=110; Width=110; TabStop=$false}
        $approve.Add_MouseClick({
            param($button, $eventArgs)
            if ($eventArgs.Button -eq [Windows.Forms.MouseButtons]::Left) { $button.FindForm().DialogResult = 'OK' }
        })
        $form.Controls.AddRange(@($label, $cancel, $approve))
        $form.AcceptButton = $cancel
        $form.CancelButton = $cancel
        return $form.ShowDialog() -eq [Windows.Forms.DialogResult]::OK
    } finally { $form.Dispose() }
}

function Start-IsolatedWsl($Name, $Packages) {
    # Fixed actions/packages and, for versioned APT, the validated candidate read
    # by Windows from system metadata. Never pass a TUI-provided string.
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $script:Wsl
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    # WSL can reject unnecessary literal quotes in ProcessStartInfo.Arguments.
    $argument = if ($Name -match '\s') { '"' + $Name + '"' } else { $Name }
    $info.Arguments = '--distribution ' + $argument + ' --cd / '
    if ($Packages) {
        $info.Arguments += '--user root --exec /usr/bin/env -i /usr/local/sbin/luchtar apt ' + $Packages
    } else {
        $info.RedirectStandardOutput = $true
        $info.Arguments += '--exec /usr/local/sbin/luchtar session'
    }
    return [Diagnostics.Process]::Start($info)
}

function Open-Luchtar([string]$Name, $Selection, $Saved, $Prepared, $Retry) {
    Assert-Name $Name
    $requests = @{41='git'; 42='gh'; 43='adb'; 44='unzip'; 45='gpg'; 46='unzip gpg';
                  50='refresh'; 51='upgrade git'; 52='upgrade gh'; 53='upgrade adb'; 54='refresh';
                  61='install git'; 62='install gh'; 63='install adb'}
    $session = Start-IsolatedWsl $Name
    try {
        $first = $session.StandardOutput.BaseStream.ReadByte()
        if ($first -ne 46) {
            $session.StandardInput.Close()
            # WSL errors can arrive on stdout in UTF-16LE. Retain the native
            # error identifier, not arbitrary subprocess output.
            $reason = 'Revisa la sesion y el aislamiento de Ubuntu. Usa luchtar -Reparar para revalidar la preparacion.'
            if ($first -ge 0) {
                $output = [IO.MemoryStream]::new()
                try {
                    $output.WriteByte([byte]$first)
                    $session.StandardOutput.BaseStream.CopyTo($output)
                    $bytes = $output.ToArray()
                } finally { $output.Dispose() }
                $encoding = if ($bytes.Length -gt 1 -and $bytes[1] -eq 0) { [Text.Encoding]::Unicode } else { [Text.Encoding]::UTF8 }
                if ($encoding.GetString($bytes) -match 'Wsl/[A-Za-z0-9_/-]+') { $reason += " ($($Matches[0]))" }
            }
            if ($Reparar -and $Retry) {
                Write-Warning $reason
                $Retry.Value = $true
                return
            }
            throw $reason
        }
        if ($Selection -and $Name -ne $Saved) { [IO.File]::WriteAllText($Selection, $Name) }
        $menu = if ($Reparar) { 'repair' } elseif ($Prepared) { 'installed' } else { 'home' }
        while (!$session.HasExited) {
            & $script:Wsl --distribution $Name --cd '~' --exec /usr/local/sbin/luchtar open $menu
            $code = $LASTEXITCODE
            if (!$code) { return }
            if (!$requests.ContainsKey($code)) { throw 'No se pudo abrir Luchtar. Revisa la instalacion y usa luchtar -Reparar si corresponde.' }
            if ($session.HasExited) { break }
            $packages = $requests[$code]
            $menu = if ($code -eq 41 -and $menu -eq 'repair') { 'repair' } elseif ($code -in 41,42,50,51,52,61,62) { 'Git y GitHub' } elseif ($code -in 43,53,54,63) { 'ADB' } else { 'AWS CLI v2' }
            $version = $null
            if ($code -in 51,52,53,61,62,63) {
                try {
                    # Read only from the selected distro, using fixed system binaries
                    # and no inherited APT configuration or user-supplied strings.
                    $package = ($packages -split ' ')[1]
                    $policy = Get-WslText @('--distribution',$Name,'--cd','/','--exec',
                        '/usr/bin/env','-i','LC_ALL=C','/usr/bin/apt-cache','policy',$package)
                    $matches = [regex]::Matches($policy, '(?m)^  Candidate: ([0-9][a-zA-Z0-9.+:~-]{0,255})\r?$')
                    if ($matches.Count -ne 1) { throw 'Candidata APT no confirmada.' }
                    $version = $matches[0].Groups[1].Value
                } catch {
                    Write-Warning 'Candidata APT no confirmada. Actualiza los indices y vuelve a consultar.'
                    continue
                }
            }
            if (!(Confirm-Packages $Name $packages $version)) {
                if ($code -eq 41) { throw 'Git es necesario para abrir Luchtar.' }
                continue
            }
            if ($session.HasExited) { break }
            if ($version) { $packages += ' ' + $version }
            $apt = Start-IsolatedWsl $Name $packages
            try {
                $apt.StandardInput.Close()
                $apt.WaitForExit()
                if ($apt.ExitCode) {
                    if ($code -eq 41) { throw 'No se pudo reparar Git.' }
                    Write-Warning 'Instalacion pendiente. Revisa APT y vuelve a Configurar.'
                }
            } finally { $apt.Dispose() }
        }
        throw 'Se perdio la sesion de Ubuntu.'
    } finally {
        $session.StandardInput.Close()
        $session.WaitForExit()
        $session.Dispose()
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $script:Wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
        Assert-HostPolicy
        $dir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Luchtar'
        $target = Join-Path $dir 'luchtar.ps1'
        if ($PSCommandPath -ne $target) {
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
            try { Register-Luchtar $PSCommandPath $target $key } finally { $key.Dispose() }
            Write-Host 'Comando registrado. Ejecuta luchtar. Si otra consola no ve el cambio, vuelve a iniciar sesion en Windows.'
            exit 0
        }
        Assert-Resolution $target
        $script:AdministrativeDigest = Read-AdministrativeDigest $target
        Start-Luchtar $Distribution (Join-Path $dir 'distribution.txt')
        exit 0
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}
) {
                    [Console]::Error.WriteLine("Restablecimiento: $([DateTimeOffset]::FromUnixTimeSeconds([long]$reset).ToLocalTime())")
                }
            } elseif ([int]$response.StatusCode -eq 429 -or $retry) {
                [Console]::Error.WriteLine('GitHub limito las solicitudes. Conserva la instalacion y repite mas tarde.')
                if ($retry -match '^\d{1,10}
    }
}
) { throw 'No se confirmo main.' }
    return $sha
}

function Get-OfficialMain($LocalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($PSCommandPath))) {
    $sha = Get-MainRevision
    if ($LocalBytes -cne (Get-OfficialFile $sha 'luchtar-install.ps1')) {
        throw 'Repite el registro con luchtar-install.ps1 del main oficial. Conserva el comando anterior.'
    }
    return $sha
}

function Get-Sha256([byte[]]$Bytes) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($algorithm.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}

function Get-AdministrativeDigest($Sha) {
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    $code = $utf8.GetString([Convert]::FromBase64String((Get-OfficialFile $Sha 'tools/wsl.py')))
    $policy = Get-OfficialFile $Sha 'local-bridge/src/project_os_bridge/distribution.py'
    $null = [Convert]::FromBase64String($policy)
    $newline = $code.IndexOf([char]10)
    if ($newline -lt 0) { throw 'Fuente administrativa invalida.' }
    $data = $code.Substring(0, $newline + 1) + 'POLICY = __import__("base64").b64decode("' +
            $policy + '")' + [char]10 + $code.Substring($newline + 1) + [char]10
    return Get-Sha256 ($utf8.GetBytes($data))
}

function Read-AdministrativeDigest($Target) {
    $receipt = Join-Path (Split-Path -Parent $Target) 'administrative.sha256'
    if (!(Test-Path -LiteralPath $receipt)) { throw 'Falta la evidencia administrativa. Repite el registro oficial.' }
    $item = Get-Item -Force -LiteralPath $receipt
    if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        $item.Length -ne 129) { throw 'Evidencia administrativa ajena. Se conserva.' }
    $value = [IO.File]::ReadAllText($receipt)
    if ($value -cnotmatch '^([0-9a-f]{64}):([0-9a-f]{64})$') { throw 'Evidencia administrativa invalida. Repite el registro oficial.' }
    $launcherHash = $Matches[1]
    $digest = $Matches[2]
    if ($launcherHash -cne (Get-Sha256 ([IO.File]::ReadAllBytes($Target)))) {
        throw 'La evidencia corresponde a otro launcher. Repite el registro oficial.'
    }
    return $digest
}

# Only official integrated bytes can be replaced; no list of prior versions.
function Assert-PreviousLauncher($Bytes, $Sha) {
    $repoName = $script:Repo.Substring('https://api.github.com/repos/'.Length)
    for ($page = 1; ; $page++) {
        $url = "$script:Repo/actions/workflows/selector-ci.yml/runs?event=push&branch=main&status=success&per_page=100&page=$page"
        $runs = @((Invoke-RestMethod $url -MaximumRedirection 0).workflow_runs)
        foreach ($run in $runs) {
            $revision = $run.head_sha
            if ($revision -cnotmatch '^[0-9a-f]{40}$' -or $revision -ceq $Sha -or
                $run.head_repository.full_name -cne $repoName -or $run.event -cne 'push' -or
                $run.head_branch -cne 'main' -or $run.status -cne 'completed' -or
                $run.conclusion -cne 'success') { continue }
            if ($Bytes -ceq (Get-OfficialFile $revision 'luchtar-install.ps1')) { return }
        }
        if ($runs.Count -lt 100) { break }
    }
    throw 'No se acredito el archivo existente. Se conserva. Revisa su procedencia y el historial de main.'
}

function Assert-Resolution($Target, [switch]$Optional) {
    $commands = @(Get-Command luchtar -All -ErrorAction SilentlyContinue)
    if (!$commands.Count -and $Optional) { return }
    if ($commands.Count -ne 1 -or $commands[0].CommandType -ne 'ExternalScript' -or $commands[0].Path -ne $Target) {
        throw 'Conflicto de comando o PATH. Revisa Get-Command luchtar -All antes de continuar.'
    }
}

function Register-Luchtar($Source, $Target, $Key) {
    $dir = Split-Path -Parent $Target
    if ($dir -match '[;%]') { throw 'Ruta incompatible con PATH.' }
    $raw = $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $kind = if ($null -eq $raw) { 'ExpandString' } else { $Key.GetValueKind('Path') }
    if ($kind -notin 'String','ExpandString') { throw 'Tipo de PATH incompatible.' }
    $user = if ($kind -eq 'ExpandString') { [Environment]::ExpandEnvironmentVariables([string]$raw) } else { $raw }
    $next = if (!$raw) { $dir } elseif ($dir -in ($user -split ';')) { $raw } else { "$raw;$dir" }
    $previous = $env:PATH
    $separator = [IO.Path]::PathSeparator
    try {
        # Also check persistent paths that may be missing from this process.
        $env:PATH = (@($previous, [Environment]::GetEnvironmentVariable('Path','Machine'), $user) |
            Where-Object { $_ }) -join $separator
        Assert-Resolution $Target -Optional
    } finally { $env:PATH = $previous }
    if ((Get-Item -Force -LiteralPath $Source).LinkType) { throw 'Descarga enlazada. Usa una carpeta privada vacia.' }
    $current = [Convert]::ToBase64String([IO.File]::ReadAllBytes($Source))
    $sha = Get-OfficialMain $current
    if (Test-Path -LiteralPath $dir) {
        $item = Get-Item -LiteralPath $dir -Force
        if (!$item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
            @(Get-ChildItem -Force -LiteralPath $dir | Where-Object {
                $_.Name -notin 'luchtar.ps1','distribution.txt','administrative.sha256' -or $_.PSIsContainer -or $_.LinkType -or
                $_.Attributes -band [IO.FileAttributes]::ReparsePoint
            }).Count) { throw 'Directorio ajeno o enlazado. Se conserva.' }
    }
    $receipt = Join-Path $dir 'administrative.sha256'
    $oldReceipt = if (Test-Path -LiteralPath $receipt) { [IO.File]::ReadAllText($receipt) }
    $digest = Get-AdministrativeDigest $sha
    $record = (Get-Sha256 ([Convert]::FromBase64String($current))) + ':' + $digest
    $old = if (Test-Path -LiteralPath $Target) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) }
    $changes = @()
    if ($null -eq $old) { $changes += "crear $Target" }
    elseif ($old -cne $current) {
        Assert-PreviousLauncher $old $sha
        $backup = "$dir.$([guid]::NewGuid()).bak"
        $changes += "renovar $Target (copia: $backup)"
    }
    if ($oldReceipt -cne $record) { $changes += 'registrar la fuente administrativa oficial' }
    if ($raw -cne $next) { $changes += "agregar $dir al PATH de usuario" }
    if ($changes.Count -and (Read-Host "main $sha. $($changes -join ', ') [s/N]") -ne 's') {
        throw 'Registro cancelado. Repite el registro cuando quieras continuar.'
    }
    if ($old -cne $current) {
        $null = [IO.Directory]::CreateDirectory($dir)
        # Keep temporary and backup files off PATH. Copy also preserves Internet zone metadata.
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        [IO.File]::Copy($Source, $tmp, $false)
        try {
            $staged = [Convert]::ToBase64String([IO.File]::ReadAllBytes($tmp))
            if ((Get-OfficialMain $staged) -cne $sha) { throw 'Cambio main. Repite el registro.' }
            if ($null -eq $old) {
                [IO.File]::Move($tmp, $Target)
            } else {
                if ((Get-Item -Force -LiteralPath $Target).LinkType -or
                    [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) -cne $old) {
                    throw 'Cambio el archivo registrado. Revisa el destino y repite el registro.'
                }
                [IO.File]::Replace($tmp, $Target, $backup)
            }
        } finally { [IO.File]::Delete($tmp) }
    }
    if ($oldReceipt -cne $record) {
        # If the launcher was replaced, the staged bytes already passed this check.
        if ($old -ceq $current -and (Get-OfficialMain $current) -cne $sha) { throw 'Cambio main. Repite el registro.' }
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        try {
            [IO.File]::WriteAllText($tmp, $record, [Text.UTF8Encoding]::new($false))
            if ($null -eq $oldReceipt) {
                [IO.File]::Move($tmp, $receipt)
            } else {
                $item = Get-Item -Force -LiteralPath $receipt
                if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
                    [IO.File]::ReadAllText($receipt) -cne $oldReceipt) {
                    throw 'Cambio la evidencia administrativa. Se conserva.'
                }
                [IO.File]::Replace($tmp, $receipt, "$tmp.bak")
            }
        } finally { [IO.File]::Delete($tmp); [IO.File]::Delete("$tmp.bak") }
    }
    try {
        if ($dir -notin ($previous -split $separator)) { $env:PATH = "$previous$separator$dir" }
        Assert-Resolution $Target
        if ($raw -cne $next) {
            if ($raw -cne $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)) {
                throw 'Cambio el PATH de usuario. Repite el registro.'
            }
            $Key.SetValue('Path', $next, $kind)
        }
    } catch {
        $env:PATH = $previous
        throw
    }
}

function Start-Luchtar($Name, $Selection) {
    $script:Support = Initialize-Wsl
    $names = (Get-WslText @('--list','--all','--quiet')) -split '\r?\n'
    if (Test-Path -LiteralPath $Selection) {
        $file = Get-Item -LiteralPath $Selection -Force
        if ($file.PSIsContainer -or $file.LinkType -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Seleccion enlazada o no regular. Se conserva.'
        }
        $saved = [IO.File]::ReadAllText($Selection)
    } else { $saved = $null }
    $explicit = [bool]$Name
    if (!$Name) {
        if ($saved) { $Name = $saved }
        elseif (!@($names | Where-Object { $_ }).Count) { $Name = 'Luchtar' }
        else {
            Write-Host "Distribuciones existentes: $($names -join ', ')"
            $Name = Read-Host 'Nombre de Ubuntu dedicada y de confianza [Luchtar]'
            if (!$Name) { $Name = 'Luchtar' }
        }
    }
    Assert-Name $Name
    $create = $Name -notin $names
    if ($create -and ($Name -ne 'Luchtar' -or ($saved -eq $Name -and !$explicit))) {
        throw "No se encontro $Name. Revisa el nombre o elige otro destino existente con luchtar."
    }
    if (!$create) { Assert-Wsl2 $Name }
    $path = Join-Path $env:USERPROFILE '.wslconfig'
    $emptyHost = $create -and !@($names | Where-Object { $_ }).Count
    $values = $null
    $unknownGlobal = $false
    if (Test-Path -LiteralPath $path) {
        $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost
        if (!$emptyHost) {
            # On an already running VM, external edits may require a restart
            # even when the file is compatible. This is not the fresh-host gate.
            $modified = (Get-Item -Force -LiteralPath $path).LastWriteTimeUtc
            foreach ($vm in (Get-Process -Name vmmemWSL -ErrorAction SilentlyContinue)) {
                try { $started = $vm.StartTime } catch { $started = $null }
                if (!$started) { $unknownGlobal = $true }
                elseif ($modified -gt $started.ToUniversalTime()) {
                    throw 'Cambio global pendiente. Guarda el trabajo y reinicia la VM de WSL antes de repetir.'
                }
            }
        }
    }
    if (!$create -and (Test-Luchtar $Name)) {
        $retry = $false
        Open-Luchtar $Name $Selection $saved $false ([ref]$retry)
        if (!$retry) { return }
    }
    if ($unknownGlobal) {
        throw 'No se confirmo el estado de la VM WSL. Guarda el trabajo, cierra WSL y repite la preparacion.'
    }
    if ($null -eq $values) { $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost }
    if (!$create -and (Read-Host "Inspeccionar $Name como root desde Windows (Python 3.12 y certificados via APT si faltan) [s/N]") -ne 's') {
        throw 'Preparacion cancelada. Repite luchtar para continuar.'
    }
    $sha = Get-OfficialMain
    $payload = Get-OfficialFile $sha 'provision.sh'
    if ($payload -cnotmatch '^[A-Za-z0-9+/]+={0,2}$') { throw 'Entrada Ubuntu no disponible.' }
    $initial = 'existing'
    if ($create) {
        if ($emptyHost -and ((Get-WslText @('--list','--all','--quiet')) -or
            (Get-WslText @('--list','--running','--quiet')))) {
            throw 'Cambio el inventario WSL. No se creo Ubuntu. Repite luchtar.'
        }
        New-Luchtar
        $initial = 'new-approved'
    }
    Start-Ubuntu $Name $payload $values $path $initial $sha
    if (!(Test-Luchtar $Name)) { throw 'Revisa el usuario predeterminado y la instalacion.' }
    Open-Luchtar $Name $Selection $saved $true
}

# Neither the terminal nor its input queue can accept this dialog. Only a
# fresh mouse click on the Windows desktop can authorize a specific proposal.
function Confirm-Packages($Name, $Packages, $Version) {
    Add-Type -AssemblyName System.Windows.Forms
    $form = [Windows.Forms.Form]@{
        Text = 'Luchtar - Ubuntu'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Width = 480; Height = 205
    }
    try {
        $effect = if ($Packages -eq 'refresh') { 'Actualizar solo los indices APT' }
        elseif ($Version) { "$Packages = $Version (APT, con dependencias, sin actualizar indices)" }
        else { "Actualizar indices e instalar con APT los paquetes que falten y sus dependencias: $Packages" }
        $label = [Windows.Forms.Label]@{
            Left = 18; Top = 16; Width = 430; Height = 85; UseMnemonic = $false
            Text = "Ubuntu ($Name)`r`n`r`n$effect"
        }
        $cancel = [Windows.Forms.Button]@{Text='Cancelar'; Left=205; Top=110; Width=110; DialogResult='Cancel'}
        $approve = [Windows.Forms.Button]@{Text='Confirmar'; Left=325; Top=110; Width=110; TabStop=$false}
        $approve.Add_MouseClick({
            param($button, $eventArgs)
            if ($eventArgs.Button -eq [Windows.Forms.MouseButtons]::Left) { $button.FindForm().DialogResult = 'OK' }
        })
        $form.Controls.AddRange(@($label, $cancel, $approve))
        $form.AcceptButton = $cancel
        $form.CancelButton = $cancel
        return $form.ShowDialog() -eq [Windows.Forms.DialogResult]::OK
    } finally { $form.Dispose() }
}

function Start-IsolatedWsl($Name, $Packages) {
    # Fixed actions/packages and, for versioned APT, the validated candidate read
    # by Windows from system metadata. Never pass a TUI-provided string.
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $script:Wsl
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    # WSL can reject unnecessary literal quotes in ProcessStartInfo.Arguments.
    $argument = if ($Name -match '\s') { '"' + $Name + '"' } else { $Name }
    $info.Arguments = '--distribution ' + $argument + ' --cd / '
    if ($Packages) {
        $info.Arguments += '--user root --exec /usr/bin/env -i /usr/local/sbin/luchtar apt ' + $Packages
    } else {
        $info.RedirectStandardOutput = $true
        $info.Arguments += '--exec /usr/local/sbin/luchtar session'
    }
    return [Diagnostics.Process]::Start($info)
}

function Open-Luchtar([string]$Name, $Selection, $Saved, $Prepared, $Retry) {
    Assert-Name $Name
    $requests = @{41='git'; 42='gh'; 43='adb'; 44='unzip'; 45='gpg'; 46='unzip gpg';
                  50='refresh'; 51='upgrade git'; 52='upgrade gh'; 53='upgrade adb'; 54='refresh';
                  61='install git'; 62='install gh'; 63='install adb'}
    $session = Start-IsolatedWsl $Name
    try {
        $first = $session.StandardOutput.BaseStream.ReadByte()
        if ($first -ne 46) {
            $session.StandardInput.Close()
            # WSL errors can arrive on stdout in UTF-16LE. Retain the native
            # error identifier, not arbitrary subprocess output.
            $reason = 'Revisa la sesion y el aislamiento de Ubuntu. Usa luchtar -Reparar para revalidar la preparacion.'
            if ($first -ge 0) {
                $output = [IO.MemoryStream]::new()
                try {
                    $output.WriteByte([byte]$first)
                    $session.StandardOutput.BaseStream.CopyTo($output)
                    $bytes = $output.ToArray()
                } finally { $output.Dispose() }
                $encoding = if ($bytes.Length -gt 1 -and $bytes[1] -eq 0) { [Text.Encoding]::Unicode } else { [Text.Encoding]::UTF8 }
                if ($encoding.GetString($bytes) -match 'Wsl/[A-Za-z0-9_/-]+') { $reason += " ($($Matches[0]))" }
            }
            if ($Reparar -and $Retry) {
                Write-Warning $reason
                $Retry.Value = $true
                return
            }
            throw $reason
        }
        if ($Selection -and $Name -ne $Saved) { [IO.File]::WriteAllText($Selection, $Name) }
        $menu = if ($Reparar) { 'repair' } elseif ($Prepared) { 'installed' } else { 'home' }
        while (!$session.HasExited) {
            & $script:Wsl --distribution $Name --cd '~' --exec /usr/local/sbin/luchtar open $menu
            $code = $LASTEXITCODE
            if (!$code) { return }
            if (!$requests.ContainsKey($code)) { throw 'No se pudo abrir Luchtar. Revisa la instalacion y usa luchtar -Reparar si corresponde.' }
            if ($session.HasExited) { break }
            $packages = $requests[$code]
            $menu = if ($code -eq 41 -and $menu -eq 'repair') { 'repair' } elseif ($code -in 41,42,50,51,52,61,62) { 'Git y GitHub' } elseif ($code -in 43,53,54,63) { 'ADB' } else { 'AWS CLI v2' }
            $version = $null
            if ($code -in 51,52,53,61,62,63) {
                try {
                    # Read only from the selected distro, using fixed system binaries
                    # and no inherited APT configuration or user-supplied strings.
                    $package = ($packages -split ' ')[1]
                    $policy = Get-WslText @('--distribution',$Name,'--cd','/','--exec',
                        '/usr/bin/env','-i','LC_ALL=C','/usr/bin/apt-cache','policy',$package)
                    $matches = [regex]::Matches($policy, '(?m)^  Candidate: ([0-9][a-zA-Z0-9.+:~-]{0,255})\r?$')
                    if ($matches.Count -ne 1) { throw 'Candidata APT no confirmada.' }
                    $version = $matches[0].Groups[1].Value
                } catch {
                    Write-Warning 'Candidata APT no confirmada. Actualiza los indices y vuelve a consultar.'
                    continue
                }
            }
            if (!(Confirm-Packages $Name $packages $version)) {
                if ($code -eq 41) { throw 'Git es necesario para abrir Luchtar.' }
                continue
            }
            if ($session.HasExited) { break }
            if ($version) { $packages += ' ' + $version }
            $apt = Start-IsolatedWsl $Name $packages
            try {
                $apt.StandardInput.Close()
                $apt.WaitForExit()
                if ($apt.ExitCode) {
                    if ($code -eq 41) { throw 'No se pudo reparar Git.' }
                    Write-Warning 'Instalacion pendiente. Revisa APT y vuelve a Configurar.'
                }
            } finally { $apt.Dispose() }
        }
        throw 'Se perdio la sesion de Ubuntu.'
    } finally {
        $session.StandardInput.Close()
        $session.WaitForExit()
        $session.Dispose()
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $script:Wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
        Assert-HostPolicy
        $dir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Luchtar'
        $target = Join-Path $dir 'luchtar.ps1'
        if ($PSCommandPath -ne $target) {
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
            try { Register-Luchtar $PSCommandPath $target $key } finally { $key.Dispose() }
            Write-Host 'Comando registrado. Ejecuta luchtar. Si otra consola no ve el cambio, vuelve a iniciar sesion en Windows.'
            exit 0
        }
        Assert-Resolution $target
        $script:AdministrativeDigest = Read-AdministrativeDigest $target
        Start-Luchtar $Distribution (Join-Path $dir 'distribution.txt')
        exit 0
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}
) { [Console]::Error.WriteLine("Retry-After: $retry segundos") }
            }
        }
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}
) { throw 'No se confirmo main.' }
    return $sha
}

function Get-OfficialMain($LocalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($PSCommandPath))) {
    $sha = Get-MainRevision
    if ($LocalBytes -cne (Get-OfficialFile $sha 'luchtar-install.ps1')) {
        throw 'Repite el registro con luchtar-install.ps1 del main oficial. Conserva el comando anterior.'
    }
    return $sha
}

function Get-Sha256([byte[]]$Bytes) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($algorithm.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}

function Get-AdministrativeDigest($Sha) {
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    $code = $utf8.GetString([Convert]::FromBase64String((Get-OfficialFile $Sha 'tools/wsl.py')))
    $policy = Get-OfficialFile $Sha 'local-bridge/src/project_os_bridge/distribution.py'
    $null = [Convert]::FromBase64String($policy)
    $newline = $code.IndexOf([char]10)
    if ($newline -lt 0) { throw 'Fuente administrativa invalida.' }
    $data = $code.Substring(0, $newline + 1) + 'POLICY = __import__("base64").b64decode("' +
            $policy + '")' + [char]10 + $code.Substring($newline + 1) + [char]10
    return Get-Sha256 ($utf8.GetBytes($data))
}

function Read-AdministrativeDigest($Target) {
    $receipt = Join-Path (Split-Path -Parent $Target) 'administrative.sha256'
    if (!(Test-Path -LiteralPath $receipt)) { throw 'Falta la evidencia administrativa. Repite el registro oficial.' }
    $item = Get-Item -Force -LiteralPath $receipt
    if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        $item.Length -ne 129) { throw 'Evidencia administrativa ajena. Se conserva.' }
    $value = [IO.File]::ReadAllText($receipt)
    if ($value -cnotmatch '^([0-9a-f]{64}):([0-9a-f]{64})$') { throw 'Evidencia administrativa invalida. Repite el registro oficial.' }
    $launcherHash = $Matches[1]
    $digest = $Matches[2]
    if ($launcherHash -cne (Get-Sha256 ([IO.File]::ReadAllBytes($Target)))) {
        throw 'La evidencia corresponde a otro launcher. Repite el registro oficial.'
    }
    return $digest
}

# Only official integrated bytes can be replaced; no list of prior versions.
function Assert-PreviousLauncher($Bytes, $Sha) {
    $repoName = $script:Repo.Substring('https://api.github.com/repos/'.Length)
    for ($page = 1; ; $page++) {
        $url = "$script:Repo/actions/workflows/selector-ci.yml/runs?event=push&branch=main&status=success&per_page=100&page=$page"
        $runs = @((Invoke-RestMethod $url -MaximumRedirection 0).workflow_runs)
        foreach ($run in $runs) {
            $revision = $run.head_sha
            if ($revision -cnotmatch '^[0-9a-f]{40}$' -or $revision -ceq $Sha -or
                $run.head_repository.full_name -cne $repoName -or $run.event -cne 'push' -or
                $run.head_branch -cne 'main' -or $run.status -cne 'completed' -or
                $run.conclusion -cne 'success') { continue }
            if ($Bytes -ceq (Get-OfficialFile $revision 'luchtar-install.ps1')) { return }
        }
        if ($runs.Count -lt 100) { break }
    }
    throw 'No se acredito el archivo existente. Se conserva. Revisa su procedencia y el historial de main.'
}

function Assert-Resolution($Target, [switch]$Optional) {
    $commands = @(Get-Command luchtar -All -ErrorAction SilentlyContinue)
    if (!$commands.Count -and $Optional) { return }
    if ($commands.Count -ne 1 -or $commands[0].CommandType -ne 'ExternalScript' -or $commands[0].Path -ne $Target) {
        throw 'Conflicto de comando o PATH. Revisa Get-Command luchtar -All antes de continuar.'
    }
}

function Register-Luchtar($Source, $Target, $Key) {
    $dir = Split-Path -Parent $Target
    if ($dir -match '[;%]') { throw 'Ruta incompatible con PATH.' }
    $raw = $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $kind = if ($null -eq $raw) { 'ExpandString' } else { $Key.GetValueKind('Path') }
    if ($kind -notin 'String','ExpandString') { throw 'Tipo de PATH incompatible.' }
    $user = if ($kind -eq 'ExpandString') { [Environment]::ExpandEnvironmentVariables([string]$raw) } else { $raw }
    $next = if (!$raw) { $dir } elseif ($dir -in ($user -split ';')) { $raw } else { "$raw;$dir" }
    $previous = $env:PATH
    $separator = [IO.Path]::PathSeparator
    try {
        # Also check persistent paths that may be missing from this process.
        $env:PATH = (@($previous, [Environment]::GetEnvironmentVariable('Path','Machine'), $user) |
            Where-Object { $_ }) -join $separator
        Assert-Resolution $Target -Optional
    } finally { $env:PATH = $previous }
    if ((Get-Item -Force -LiteralPath $Source).LinkType) { throw 'Descarga enlazada. Usa una carpeta privada vacia.' }
    $current = [Convert]::ToBase64String([IO.File]::ReadAllBytes($Source))
    $sha = Get-OfficialMain $current
    if (Test-Path -LiteralPath $dir) {
        $item = Get-Item -LiteralPath $dir -Force
        if (!$item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
            @(Get-ChildItem -Force -LiteralPath $dir | Where-Object {
                $_.Name -notin 'luchtar.ps1','distribution.txt','administrative.sha256' -or $_.PSIsContainer -or $_.LinkType -or
                $_.Attributes -band [IO.FileAttributes]::ReparsePoint
            }).Count) { throw 'Directorio ajeno o enlazado. Se conserva.' }
    }
    $receipt = Join-Path $dir 'administrative.sha256'
    $oldReceipt = if (Test-Path -LiteralPath $receipt) { [IO.File]::ReadAllText($receipt) }
    $digest = Get-AdministrativeDigest $sha
    $record = (Get-Sha256 ([Convert]::FromBase64String($current))) + ':' + $digest
    $old = if (Test-Path -LiteralPath $Target) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) }
    $changes = @()
    if ($null -eq $old) { $changes += "crear $Target" }
    elseif ($old -cne $current) {
        Assert-PreviousLauncher $old $sha
        $backup = "$dir.$([guid]::NewGuid()).bak"
        $changes += "renovar $Target (copia: $backup)"
    }
    if ($oldReceipt -cne $record) { $changes += 'registrar la fuente administrativa oficial' }
    if ($raw -cne $next) { $changes += "agregar $dir al PATH de usuario" }
    if ($changes.Count -and (Read-Host "main $sha. $($changes -join ', ') [s/N]") -ne 's') {
        throw 'Registro cancelado. Repite el registro cuando quieras continuar.'
    }
    if ($old -cne $current) {
        $null = [IO.Directory]::CreateDirectory($dir)
        # Keep temporary and backup files off PATH. Copy also preserves Internet zone metadata.
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        [IO.File]::Copy($Source, $tmp, $false)
        try {
            $staged = [Convert]::ToBase64String([IO.File]::ReadAllBytes($tmp))
            if ((Get-OfficialMain $staged) -cne $sha) { throw 'Cambio main. Repite el registro.' }
            if ($null -eq $old) {
                [IO.File]::Move($tmp, $Target)
            } else {
                if ((Get-Item -Force -LiteralPath $Target).LinkType -or
                    [Convert]::ToBase64String([IO.File]::ReadAllBytes($Target)) -cne $old) {
                    throw 'Cambio el archivo registrado. Revisa el destino y repite el registro.'
                }
                [IO.File]::Replace($tmp, $Target, $backup)
            }
        } finally { [IO.File]::Delete($tmp) }
    }
    if ($oldReceipt -cne $record) {
        # If the launcher was replaced, the staged bytes already passed this check.
        if ($old -ceq $current -and (Get-OfficialMain $current) -cne $sha) { throw 'Cambio main. Repite el registro.' }
        $tmp = "$dir.$([guid]::NewGuid()).tmp"
        try {
            [IO.File]::WriteAllText($tmp, $record, [Text.UTF8Encoding]::new($false))
            if ($null -eq $oldReceipt) {
                [IO.File]::Move($tmp, $receipt)
            } else {
                $item = Get-Item -Force -LiteralPath $receipt
                if ($item.PSIsContainer -or $item.LinkType -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
                    [IO.File]::ReadAllText($receipt) -cne $oldReceipt) {
                    throw 'Cambio la evidencia administrativa. Se conserva.'
                }
                [IO.File]::Replace($tmp, $receipt, "$tmp.bak")
            }
        } finally { [IO.File]::Delete($tmp); [IO.File]::Delete("$tmp.bak") }
    }
    try {
        if ($dir -notin ($previous -split $separator)) { $env:PATH = "$previous$separator$dir" }
        Assert-Resolution $Target
        if ($raw -cne $next) {
            if ($raw -cne $Key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)) {
                throw 'Cambio el PATH de usuario. Repite el registro.'
            }
            $Key.SetValue('Path', $next, $kind)
        }
    } catch {
        $env:PATH = $previous
        throw
    }
}

function Start-Luchtar($Name, $Selection) {
    $script:Support = Initialize-Wsl
    $names = (Get-WslText @('--list','--all','--quiet')) -split '\r?\n'
    if (Test-Path -LiteralPath $Selection) {
        $file = Get-Item -LiteralPath $Selection -Force
        if ($file.PSIsContainer -or $file.LinkType -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Seleccion enlazada o no regular. Se conserva.'
        }
        $saved = [IO.File]::ReadAllText($Selection)
    } else { $saved = $null }
    $explicit = [bool]$Name
    if (!$Name) {
        if ($saved) { $Name = $saved }
        elseif (!@($names | Where-Object { $_ }).Count) { $Name = 'Luchtar' }
        else {
            Write-Host "Distribuciones existentes: $($names -join ', ')"
            $Name = Read-Host 'Nombre de Ubuntu dedicada y de confianza [Luchtar]'
            if (!$Name) { $Name = 'Luchtar' }
        }
    }
    Assert-Name $Name
    $create = $Name -notin $names
    if ($create -and ($Name -ne 'Luchtar' -or ($saved -eq $Name -and !$explicit))) {
        throw "No se encontro $Name. Revisa el nombre o elige otro destino existente con luchtar."
    }
    if (!$create) { Assert-Wsl2 $Name }
    $path = Join-Path $env:USERPROFILE '.wslconfig'
    $emptyHost = $create -and !@($names | Where-Object { $_ }).Count
    $values = $null
    $unknownGlobal = $false
    if (Test-Path -LiteralPath $path) {
        $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost
        if (!$emptyHost) {
            # On an already running VM, external edits may require a restart
            # even when the file is compatible. This is not the fresh-host gate.
            $modified = (Get-Item -Force -LiteralPath $path).LastWriteTimeUtc
            foreach ($vm in (Get-Process -Name vmmemWSL -ErrorAction SilentlyContinue)) {
                try { $started = $vm.StartTime } catch { $started = $null }
                if (!$started) { $unknownGlobal = $true }
                elseif ($modified -gt $started.ToUniversalTime()) {
                    throw 'Cambio global pendiente. Guarda el trabajo y reinicia la VM de WSL antes de repetir.'
                }
            }
        }
    }
    if (!$create -and (Test-Luchtar $Name)) {
        $retry = $false
        Open-Luchtar $Name $Selection $saved $false ([ref]$retry)
        if (!$retry) { return }
    }
    if ($unknownGlobal) {
        throw 'No se confirmo el estado de la VM WSL. Guarda el trabajo, cierra WSL y repite la preparacion.'
    }
    if ($null -eq $values) { $values = Set-WslPolicy $path $script:Support -CreateLuchtar:$create -EmptyHost:$emptyHost }
    if (!$create -and (Read-Host "Inspeccionar $Name como root desde Windows (Python 3.12 y certificados via APT si faltan) [s/N]") -ne 's') {
        throw 'Preparacion cancelada. Repite luchtar para continuar.'
    }
    $sha = Get-OfficialMain
    $payload = Get-OfficialFile $sha 'provision.sh'
    if ($payload -cnotmatch '^[A-Za-z0-9+/]+={0,2}$') { throw 'Entrada Ubuntu no disponible.' }
    $initial = 'existing'
    if ($create) {
        if ($emptyHost -and ((Get-WslText @('--list','--all','--quiet')) -or
            (Get-WslText @('--list','--running','--quiet')))) {
            throw 'Cambio el inventario WSL. No se creo Ubuntu. Repite luchtar.'
        }
        New-Luchtar
        $initial = 'new-approved'
    }
    Start-Ubuntu $Name $payload $values $path $initial $sha
    if (!(Test-Luchtar $Name)) { throw 'Revisa el usuario predeterminado y la instalacion.' }
    Open-Luchtar $Name $Selection $saved $true
}

# Neither the terminal nor its input queue can accept this dialog. Only a
# fresh mouse click on the Windows desktop can authorize a specific proposal.
function Confirm-Packages($Name, $Packages, $Version) {
    Add-Type -AssemblyName System.Windows.Forms
    $form = [Windows.Forms.Form]@{
        Text = 'Luchtar - Ubuntu'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Width = 480; Height = 205
    }
    try {
        $effect = if ($Packages -eq 'refresh') { 'Actualizar solo los indices APT' }
        elseif ($Version) { "$Packages = $Version (APT, con dependencias, sin actualizar indices)" }
        else { "Actualizar indices e instalar con APT los paquetes que falten y sus dependencias: $Packages" }
        $label = [Windows.Forms.Label]@{
            Left = 18; Top = 16; Width = 430; Height = 85; UseMnemonic = $false
            Text = "Ubuntu ($Name)`r`n`r`n$effect"
        }
        $cancel = [Windows.Forms.Button]@{Text='Cancelar'; Left=205; Top=110; Width=110; DialogResult='Cancel'}
        $approve = [Windows.Forms.Button]@{Text='Confirmar'; Left=325; Top=110; Width=110; TabStop=$false}
        $approve.Add_MouseClick({
            param($button, $eventArgs)
            if ($eventArgs.Button -eq [Windows.Forms.MouseButtons]::Left) { $button.FindForm().DialogResult = 'OK' }
        })
        $form.Controls.AddRange(@($label, $cancel, $approve))
        $form.AcceptButton = $cancel
        $form.CancelButton = $cancel
        return $form.ShowDialog() -eq [Windows.Forms.DialogResult]::OK
    } finally { $form.Dispose() }
}

function Start-IsolatedWsl($Name, $Packages) {
    # Fixed actions/packages and, for versioned APT, the validated candidate read
    # by Windows from system metadata. Never pass a TUI-provided string.
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $script:Wsl
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    # WSL can reject unnecessary literal quotes in ProcessStartInfo.Arguments.
    $argument = if ($Name -match '\s') { '"' + $Name + '"' } else { $Name }
    $info.Arguments = '--distribution ' + $argument + ' --cd / '
    if ($Packages) {
        $info.Arguments += '--user root --exec /usr/bin/env -i /usr/local/sbin/luchtar apt ' + $Packages
    } else {
        $info.RedirectStandardOutput = $true
        $info.Arguments += '--exec /usr/local/sbin/luchtar session'
    }
    return [Diagnostics.Process]::Start($info)
}

function Open-Luchtar([string]$Name, $Selection, $Saved, $Prepared, $Retry) {
    Assert-Name $Name
    $requests = @{41='git'; 42='gh'; 43='adb'; 44='unzip'; 45='gpg'; 46='unzip gpg';
                  50='refresh'; 51='upgrade git'; 52='upgrade gh'; 53='upgrade adb'; 54='refresh';
                  61='install git'; 62='install gh'; 63='install adb'}
    $session = Start-IsolatedWsl $Name
    try {
        $first = $session.StandardOutput.BaseStream.ReadByte()
        if ($first -ne 46) {
            $session.StandardInput.Close()
            # WSL errors can arrive on stdout in UTF-16LE. Retain the native
            # error identifier, not arbitrary subprocess output.
            $reason = 'Revisa la sesion y el aislamiento de Ubuntu. Usa luchtar -Reparar para revalidar la preparacion.'
            if ($first -ge 0) {
                $output = [IO.MemoryStream]::new()
                try {
                    $output.WriteByte([byte]$first)
                    $session.StandardOutput.BaseStream.CopyTo($output)
                    $bytes = $output.ToArray()
                } finally { $output.Dispose() }
                $encoding = if ($bytes.Length -gt 1 -and $bytes[1] -eq 0) { [Text.Encoding]::Unicode } else { [Text.Encoding]::UTF8 }
                if ($encoding.GetString($bytes) -match 'Wsl/[A-Za-z0-9_/-]+') { $reason += " ($($Matches[0]))" }
            }
            if ($Reparar -and $Retry) {
                Write-Warning $reason
                $Retry.Value = $true
                return
            }
            throw $reason
        }
        if ($Selection -and $Name -ne $Saved) { [IO.File]::WriteAllText($Selection, $Name) }
        $menu = if ($Reparar) { 'repair' } elseif ($Prepared) { 'installed' } else { 'home' }
        while (!$session.HasExited) {
            & $script:Wsl --distribution $Name --cd '~' --exec /usr/local/sbin/luchtar open $menu
            $code = $LASTEXITCODE
            if (!$code) { return }
            if (!$requests.ContainsKey($code)) { throw 'No se pudo abrir Luchtar. Revisa la instalacion y usa luchtar -Reparar si corresponde.' }
            if ($session.HasExited) { break }
            $packages = $requests[$code]
            $menu = if ($code -eq 41 -and $menu -eq 'repair') { 'repair' } elseif ($code -in 41,42,50,51,52,61,62) { 'Git y GitHub' } elseif ($code -in 43,53,54,63) { 'ADB' } else { 'AWS CLI v2' }
            $version = $null
            if ($code -in 51,52,53,61,62,63) {
                try {
                    # Read only from the selected distro, using fixed system binaries
                    # and no inherited APT configuration or user-supplied strings.
                    $package = ($packages -split ' ')[1]
                    $policy = Get-WslText @('--distribution',$Name,'--cd','/','--exec',
                        '/usr/bin/env','-i','LC_ALL=C','/usr/bin/apt-cache','policy',$package)
                    $matches = [regex]::Matches($policy, '(?m)^  Candidate: ([0-9][a-zA-Z0-9.+:~-]{0,255})\r?$')
                    if ($matches.Count -ne 1) { throw 'Candidata APT no confirmada.' }
                    $version = $matches[0].Groups[1].Value
                } catch {
                    Write-Warning 'Candidata APT no confirmada. Actualiza los indices y vuelve a consultar.'
                    continue
                }
            }
            if (!(Confirm-Packages $Name $packages $version)) {
                if ($code -eq 41) { throw 'Git es necesario para abrir Luchtar.' }
                continue
            }
            if ($session.HasExited) { break }
            if ($version) { $packages += ' ' + $version }
            $apt = Start-IsolatedWsl $Name $packages
            try {
                $apt.StandardInput.Close()
                $apt.WaitForExit()
                if ($apt.ExitCode) {
                    if ($code -eq 41) { throw 'No se pudo reparar Git.' }
                    Write-Warning 'Instalacion pendiente. Revisa APT y vuelve a Configurar.'
                }
            } finally { $apt.Dispose() }
        }
        throw 'Se perdio la sesion de Ubuntu.'
    } finally {
        $session.StandardInput.Close()
        $session.WaitForExit()
        $session.Dispose()
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $script:Wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
        Assert-HostPolicy
        $dir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Luchtar'
        $target = Join-Path $dir 'luchtar.ps1'
        if ($PSCommandPath -ne $target) {
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
            try { Register-Luchtar $PSCommandPath $target $key } finally { $key.Dispose() }
            Write-Host 'Comando registrado. Ejecuta luchtar. Si otra consola no ve el cambio, vuelve a iniciar sesion en Windows.'
            exit 0
        }
        Assert-Resolution $target
        $script:AdministrativeDigest = Read-AdministrativeDigest $target
        Start-Luchtar $Distribution (Join-Path $dir 'distribution.txt')
        exit 0
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}
