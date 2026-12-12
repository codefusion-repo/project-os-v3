# Windows PowerShell 5.1 or PowerShell 7. No Git or Linux interop required.
[CmdletBinding(DefaultParameterSetName='Open')]
param(
    [Parameter(ParameterSetName='Install', Mandatory)][switch]$Install,
    [Parameter(ParameterSetName='Open', Position=0)][string]$Distribution = 'Luchtar'
)
$ErrorActionPreference = 'Stop'

function Get-WslText([string[]]$Arguments) {
    $output = & $script:Wsl @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Fallo de wsl $Arguments. Comprueba WSL2 y reinicia Windows si esta pendiente." }
    return (($output -join [Environment]::NewLine).Replace([string][char]0, '').Trim())
}

function Initialize-Wsl {
    $version = & $script:Wsl --version
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Se instalara WSL sin distribuciones mediante Windows.'
        $process = Start-Process -FilePath $script:Wsl -ArgumentList '--install','--no-distribution' -Verb RunAs -Wait -PassThru
        if ($process.ExitCode -in 3010,1641) { throw 'Reinicia Windows y repite el mismo comando.' }
        if ($process.ExitCode) { throw 'WSL no instalado. Revisa la virtualizacion y las caracteristicas de Windows.' }
    }
    $version = Get-WslText @('--version')
    if ($version -notmatch '(\d+\.\d+\.\d+(?:\.\d+)?)') { throw 'Version de WSL indeterminada. Comprueba wsl --version.' }
    $release = [version]$Matches[1]
    $null = Get-WslText @('--status')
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
    $lines = [regex]::Split($Text, '(?<=\n)')
    $section = ''
    $values = @{}
    $changes = @()
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i]
        if ($line -match '^\s*\[([^\]]+)\]') { $section = $Matches[1]; continue }
        if ($section -ne 'wsl2' -or $line -notmatch '^(\s*(\w+)\s*=\s*)([^#;\r\n]*?)(\s*(?:[#;].*)?\s*)$') { continue }
        $prefix, $key, $value, $suffix = $Matches[1], $Matches[2], $Matches[3], $Matches[4]
        if ($key -notin 'memory','processors','swap','firewall','networkingMode') { continue }
        if ($values.ContainsKey($key)) { throw "Clave duplicada en .wslconfig: $key. Revisa el archivo." }
        $wanted = $value
        if ($key -eq 'networkingMode' -and !$Support.Network) {
            if ($value -ne 'nat') {
                $changes += 'comentar networkingMode para usar NAT nativo'
                $lines[$i] = '# ' + $line
            }
            $values[$key] = $null
            continue
        }
        switch ($key) {
            firewall {
                if ($value -ne 'true') {
                    if (-not $Support.Network) { throw 'Revisa firewall y compatibilidad de Windows antes de continuar.' }
                    $wanted = 'true'
                }
            }
            networkingMode {
                if ($value -eq 'mirrored' -and $UseNat -or
                    $value -notin 'nat','mirrored','virtioproxy','consomme','bridged') { $wanted = 'nat' }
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
                if ($null -eq $bytes -or ($key -eq 'swap' -and $bytes -gt 0 -and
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

function Set-WslPolicy($Path, $Support, [switch]$UseNat) {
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
    if ($exists -and !$plan.Changes.Count) { return $plan.Values }
    $tmp = "$Path.$([guid]::NewGuid())"
    if ($exists) {
        $backup = "$tmp.bak"
        Write-Host "Correcciones para TODAS las distribuciones WSL2: $($plan.Changes -join ', '). Copia: $backup"
        if ((Read-Host 'Aplicar cambios globales [s/N]') -ne 's') { throw 'Correccion pendiente. Archivo original intacto.' }
    } else {
        Write-Host "Nueva .wslconfig para todas las distribuciones WSL2:"
        Write-Host $plan.Text
    }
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
    $active = Get-WslText @('--list','--running','--quiet')
    if ($active) {
        throw 'Configuracion global pendiente. Guarda el trabajo de todas las distribuciones, cierra WSL y repite tras reiniciar la VM.'
    }
    return $plan.Values
}

function Initialize-Luchtar {
    $names = (Get-WslText @('--list','--all','--quiet')) -split '\r?\n'
    if ('Luchtar' -notin $names) {
        if (!$script:Support.Named -or (Get-WslText @('--help')) -notmatch '--name') {
            throw 'Actualiza WSL para instalar Ubuntu 24.04 con nombre Luchtar.'
        }
        Write-Host 'Se creara solo Luchtar. Si Ubuntu solicita una cuenta inicial, elige wsladmin.'
        & $script:Wsl --install Ubuntu-24.04 --name Luchtar --version 2 --no-launch
        if ($LASTEXITCODE) { throw 'No se confirmo el alta. Revisa WSL2 y repite tras reiniciar Windows si se solicita.' }
    }
    if ((Get-WslText @('--list','--verbose')) -notmatch '(?m)^\s*\*?\s*Luchtar\s+.+\s+2\s*$') {
        throw 'No se confirmo Luchtar en WSL2. Revisa el destino, sin eliminarlo.'
    }
}

function Start-Ubuntu($Payload, $Values, $Path) {
    $mode = if ($Values.networkingMode -in 'nat','mirrored') { $Values.networkingMode.ToLowerInvariant() } else { '-' }
    $cpu = if ($Values.processors) { $Values.processors } else { '-' }
    $stamp = ([DateTimeOffset](Get-Item -Force -LiteralPath $Path).LastWriteTimeUtc).ToUnixTimeSeconds()
    # Parameters are data, never shell source. Keep the native console for PAM and the TUI.
    $prepare = 'set -eu; umask 077; d=$(mktemp -d /run/luchtar.XXXXXXXX); trap ''rm -f $d/start; rmdir $d'' EXIT; printf %s $1 | base64 -d >$d/start; shift; /bin/sh $d/start $@'
    $params = @('--distribution','Luchtar','--user','root','--cd','/','--exec',
                '/usr/bin/env','-i','PATH=/usr/sbin:/usr/bin:/sbin:/bin','HOME=/root','/bin/sh','-c',
                $prepare,'sh',$Payload,$mode,(Get-KiB $Values.memory -Memory),$cpu,(Get-KiB $Values.swap),$stamp)
    & $script:Wsl @params
    if ($LASTEXITCODE -eq 75) {
        if ((Read-Host 'Guardar trabajo antes de terminar solo Luchtar. Continuar [s/N]') -ne 's') {
            throw 'Reinicio de Luchtar pendiente.'
        }
        & $script:Wsl --terminate Luchtar
        if ($LASTEXITCODE) { throw 'No se pudo terminar Luchtar.' }
        & $script:Wsl @params
    }
    if ($LASTEXITCODE -eq 76 -and $mode -eq 'mirrored') {
        $null = Set-WslPolicy $Path $script:Support -UseNat
        throw 'Comprueba la red NAT tras reiniciar la VM WSL y repite la entrada.'
    }
    if ($LASTEXITCODE) { throw 'Preparacion pendiente. Revisa el diagnostico de Ubuntu antes de repetir.' }
}

function Start-Provision {
    $repo = 'https://api.github.com/repos/codefusion-repo/project-os-v3'
    $sha = (Invoke-RestMethod "$repo/git/ref/heads/main" -MaximumRedirection 0).object.sha
    if ($sha -cnotmatch '^[0-9a-f]{40}$') { throw 'No se confirmo main.' }
    $entry = Invoke-RestMethod "$repo/contents/provision.ps1?ref=$sha" -MaximumRedirection 0
    if ([Convert]::ToBase64String([IO.File]::ReadAllBytes($PSCommandPath)) -cne ($entry.content -replace '\s','')) {
        throw 'Obtiene de nuevo provision.ps1 del main oficial.'
    }
    $payload = (Invoke-RestMethod "$repo/contents/provision.sh?ref=$sha" -MaximumRedirection 0).content -replace '\s',''
    if ($payload -cnotmatch '^[A-Za-z0-9+/]+={0,2}$') { throw 'Entrada Ubuntu no disponible.' }
    $script:Support = Initialize-Wsl
    $path = Join-Path $env:USERPROFILE '.wslconfig'
    $values = Set-WslPolicy $path $script:Support
    $modified = (Get-Item -Force -LiteralPath $path).LastWriteTimeUtc
    foreach ($vm in (Get-Process -Name vmmemWSL -ErrorAction SilentlyContinue)) {
        if ($vm.StartTime -and $modified -gt $vm.StartTime.ToUniversalTime()) {
            throw 'Cambio global pendiente. Guarda el trabajo y reinicia la VM de WSL antes de repetir.'
        }
    }
    Initialize-Luchtar
    Start-Ubuntu $payload $values $path
}

# Neither the terminal nor its input queue can accept this dialog. Only a
# fresh mouse click on the Windows desktop can authorize a specific proposal.
function Confirm-Packages($Name, $Packages) {
    Add-Type -AssemblyName System.Windows.Forms
    $form = [Windows.Forms.Form]@{
        Text = 'Luchtar - Ubuntu'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Width = 480; Height = 205
    }
    try {
        $label = [Windows.Forms.Label]@{
            Left = 18; Top = 16; Width = 430; Height = 85; UseMnemonic = $false
            Text = "Ubuntu ($Name)`r`n`r`nActualizar indices e instalar con APT los paquetes que falten y sus dependencias: $Packages"
        }
        $cancel = [Windows.Forms.Button]@{Text='Cancelar'; Left=205; Top=110; Width=110; DialogResult='Cancel'}
        $approve = [Windows.Forms.Button]@{Text='Instalar'; Left=325; Top=110; Width=110; TabStop=$false}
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
    # Only fixed arguments from this script. Never pass a TUI-provided string.
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $script:Wsl
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.Arguments = '--distribution "' + $Name + '" --cd / '
    if ($Packages) {
        $info.Arguments += '--user root --exec /usr/bin/env -i /usr/local/sbin/luchtar apt ' + $Packages
    } else {
        $info.RedirectStandardOutput = $true
        $info.Arguments += '--exec /usr/local/sbin/luchtar session'
    }
    return [Diagnostics.Process]::Start($info)
}

function Open-Luchtar([string]$Name) {
    if (!$Name -or $Name -match '[\x00-\x1f"\\/]') { throw 'Nombre de distribucion invalido.' }
    $requests = @{41='git'; 42='gh'; 43='adb'; 44='unzip'; 45='gpg'; 46='unzip gpg'}
    $session = Start-IsolatedWsl $Name
    try {
        if ($session.StandardOutput.BaseStream.ReadByte() -ne 46) { throw 'Revisa la instalacion de Ubuntu y su sesion.' }
        $menu = 'home'
        while (!$session.HasExited) {
            & $script:Wsl --distribution $Name --cd '~' --exec /usr/local/sbin/luchtar open $menu
            $code = $LASTEXITCODE
            if (!$code) { return }
            if (!$requests.ContainsKey($code)) { throw 'No se pudo abrir Luchtar. Revisa la instalacion.' }
            if ($session.HasExited) { break }
            $packages = $requests[$code]
            $menu = if ($code -le 42) { 'Git y GitHub' } elseif ($code -eq 43) { 'ADB' } else { 'AWS CLI v2' }
            if (!(Confirm-Packages $Name $packages)) {
                if ($code -eq 41) { throw 'Git es necesario para abrir Luchtar.' }
                continue
            }
            if ($session.HasExited) { break }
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
    $script:Wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
    if ($Install) { Start-Provision }
    Open-Luchtar $Distribution
}
