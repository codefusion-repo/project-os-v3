# No WSL, USB hardware, registry writes or Task Scheduler changes.
. (Join-Path $PSScriptRoot '../luchtar-install.ps1')

function Check($Condition, $Label) {
    if (!$Condition) { throw "USB regression: $Label" }
}

function Expect-Failure($Action, $Pattern) {
    try { & $Action } catch {
        if ($_.Exception.Message -notmatch $Pattern) { throw }
        return
    }
    throw "Missing failure: $Pattern"
}

$windowsHost = $env:OS -eq 'Windows_NT'
$script:Usbipd = Join-Path $PSHOME $(if ($windowsHost) { 'powershell.exe' } else { 'pwsh' })
$native = '-NoProfile -NonInteractive -Command "[Console]::Error.WriteLine(''usbipd: info: PRIVATE''); [Console]::WriteLine(''ok''); exit '
Check ((Invoke-Usbipd ($native + '0"')).Trim() -ceq 'ok') 'native stderr with exit 0'
Expect-Failure { Invoke-Usbipd ($native + '7"') } '^usbipd exit=7$'
Check ($ErrorActionPreference -eq 'Stop') 'error policy unchanged'
Write-Host "Native stderr and exit codes passed on $($PSVersionTable.PSVersion)"

# A child that fills both pipes and stalls must leave no client running.
$marker = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString() + '.ps1')
try {
    [IO.File]::WriteAllText($marker, @'
[IO.File]::WriteAllText("$PSCommandPath.pid", [string]$PID)
[Console]::Error.WriteLine(('x' * 131072))
[Console]::WriteLine(('y' * 131072))
Start-Sleep -Seconds 30
'@)
    $clock = [Diagnostics.Stopwatch]::StartNew()
    Expect-Failure { Invoke-Usbipd ('-NoProfile -NonInteractive -File "' + $marker + '"') -TimeoutMs 3000 } '^usbipd timeout$'
    Check ($clock.Elapsed.TotalSeconds -lt 10) 'bounded native call'
    $childId = [int][IO.File]::ReadAllText("$marker.pid")
    Check (!(Get-Process -Id $childId -ErrorAction SilentlyContinue)) 'only the stalled child exited'
    Check ((Invoke-Usbipd ($native + '0"')).Trim() -ceq 'ok') 'successful call after timeout'
} finally {
    [IO.File]::Delete($marker)
    [IO.File]::Delete("$marker.pid")
}
Write-Host 'Bounded native process and recovery passed'

function New-UsbFixture {
    return @{InstanceId='USB\VID_1234&PID_ABCD\TestPhone1'; BusId='2-5'; PersistedGuid='fixture'; ClientIPAddress=$null; IsForced=$false}
}

& {
    $phone = New-UsbFixture
    $expected = Get-UsbIdentity $phone
    $events = [Collections.Generic.List[string]]::new()
    $script:Wsl = 'Test-WslHint'
    function Test-WslHint {
        $script:LASTEXITCODE = 0
        Check (($args[0..7] -join ' ') -ceq '--distribution Distro --cd ~ --exec /usr/bin/python3 -IB .local/share/luchtar/local-bridge/src/project_os_bridge/android_usb.py') 'unprivileged helper'
        if ($args.Count -eq 8) { return $answer }
        Check ($args.Count -eq 10 -and $args[8] -ceq $expected -and $args[9] -ceq '1234:abcd') 'no raw serial or busid'
        $events.Add('hint')
        return 'ready'
    }
    function Get-WslText { $running }
    function Invoke-UsbEntry($Name, $Action) {
        Check ($Action -eq 'usb-state') 'no grant during inventory'
        return 'idle'
    }
    function Get-UsbInventory { $events.Add('state'); return $devices }
    function Invoke-Usbipd { throw 'no attach during inventory' }
    $running = 'Distro'
    $answer = $expected
    $progress = @{}
    $devices = @($phone, $phone)
    Sync-TrustedUsb 'Distro' $progress
    $devices = @($phone)
    $phone.IsForced = $true
    Sync-TrustedUsb 'Distro' $progress
    $phone.IsForced = $false
    Sync-TrustedUsb 'Distro' $progress
    Sync-TrustedUsb 'Distro' $progress
    Check (($events -join ',') -ceq 'state,state,state,hint') 'unique enrolled phone and cache'
    $running = ''
    Sync-TrustedUsb 'Distro' $progress
    Check (!$progress.ContainsKey('NextInventory')) 'forget cache after shutdown'
    $running = 'Distro'
    $answer = 'ready'
    Sync-TrustedUsb 'Distro' $progress
    Check ($events.Count -eq 4) 'no device enumeration for a valid cache'
    Expect-Failure { Invoke-UsbInventoryHint 'Distro' $expected 'invalid' } '^Inventario USB incompatible'
}
Write-Host 'Automatic USB inventory passed'

& {
    $phone = New-UsbFixture
    $fingerprint = Get-UsbIdentity $phone
    $trace = [Collections.Generic.List[string]]::new()
    function Get-WslText { 'Distro' }
    function Get-UsbInventory {
        $trace.Add('state')
        return $phone
    }
    function Invoke-UsbEntry($Name, $Action) {
        $trace.Add($Action)
        if ($Action -ne 'usb-state') { return }
        if ($trace.Contains('attach') -and $expiredDuringAttach) { return 'idle' }
        if (@($trace | Where-Object { $_ -eq 'state' }).Count -lt 2) { return $fingerprint }
        if ($finalReservation -eq 'revoked') { throw 'revoked' }
        return $finalReservation
    }
    function Invoke-Usbipd($Arguments) {
        $trace.Add('attach')
        if ($uncertain) {
            $phone.ClientIPAddress = '127.0.0.1'
            throw 'usbipd timeout'
        }
    }
    foreach ($finalReservation in 'idle',('a' * 64),'revoked') {
        $trace.Clear()
        if ($finalReservation -eq 'revoked') { Expect-Failure { Sync-TrustedUsb 'Distro' } '^revoked$' }
        else { Sync-TrustedUsb 'Distro' }
        Check (($trace -join ',') -ceq 'usb-state,state,state,usb-state') 'reservation lost during final inventory'
    }
    $trace.Clear()
    Check (Connect-TrustedUsb 'Distro' $fingerprint $phone -Enroll) 'initial enrollment'
    Check (($trace -join ',') -ceq 'state,attach') 'explicit enrollment before first session'
    $trace.Clear()
    $finalReservation = $fingerprint
    $expiredDuringAttach = $true
    Sync-TrustedUsb 'Distro'
    Check ($trace.Contains('attach') -and !$trace.Contains('usb-grant')) 'no grant after expiration during attach'

    $trace.Clear()
    $expiredDuringAttach = $false
    $uncertain = $true
    $history = [Collections.Generic.List[string]]::new()
    $rounds = [Collections.Generic.List[int]]::new()
    function Get-ScheduledTask { return $rounds.Count -lt 2 }
    function Set-UsbFailure($Name, $Failure) { $history.Add($Failure) }
    function Start-Sleep($Seconds) {
        $rounds.Add($Seconds)
        if ($Seconds -eq 6) { Check (!$trace.Contains('usb-grant')) 'timeout cannot grant permissions' }
    }
    Invoke-UsbMonitor 'Distro' 'fixture'
    Check (($history -join ',') -ceq 'CONEXION usbipd timeout reintento=6s,') 'timeout diagnostic and reset'
    Check (($rounds -join ',') -eq '6,3') 'timeout retry then normal polling'
    Check (@($trace | Where-Object { $_ -eq 'attach' }).Count -eq 1) 'no duplicate attach'
    Check ($trace[-1] -eq 'usb-grant' -and $trace.LastIndexOf('state') -gt $trace.IndexOf('attach') -and
        $trace.LastIndexOf('usb-state') -gt $trace.LastIndexOf('state')) 'fresh inventory and reservation before grant'
}
Write-Host 'Reservation changes and uncertain attachment passed'

& {
    $phone = New-UsbFixture
    $requested = Get-UsbIdentity $phone
    $events = [Collections.Generic.List[string]]::new()
    $retries = [Collections.Generic.List[int]]::new()
    function Get-WslText { 'Distro' }
    function Get-ScheduledTask { return $retries.Count -lt 6 }
    function Start-Sleep($Seconds) { $retries.Add($Seconds) }
    function Invoke-UsbEntry($Name, $Action) {
        if ($Action -eq 'usb-state') { return $requested }
        $events.Add($Action)
    }
    function Set-UsbFailure($Name, $Failure) { $events.Add("status=$Failure") }
    function Invoke-Usbipd($Arguments) {
        if ($Arguments -eq 'state') {
            if ($invalid) { return 'PRIVATE' }
            return ConvertTo-Json @{Devices=@($phone)}
        }
        Check ($Arguments -ceq 'attach --wsl Distro --busid 2-5') 'trusted connection only'
        if ($retries.Count -lt 5) { throw 'usbipd exit=7' }
    }
    $invalid = $true
    Expect-Failure { Get-UsbInventory } '^Inventario USB incompatible\.$'
    $invalid = $false
    Invoke-UsbMonitor 'Distro' 'fixture'
    Check (($retries -join ',') -eq '6,12,24,30,30,3') 'bounded retry and recovery'
    $expected = @('6','12','24','30') | ForEach-Object { "status=CONEXION usbipd exit=7 reintento=$($_)s" }
    Check (($events -join ',') -ceq (($expected + @('usb-grant','status=')) -join ',')) 'failure deduplication and grant only on success'

    function Get-UsbFailure { return $saved }
    function Write-Host($Message) { $Message }
    $saved = 'PRIVATE'
    $task = @{State='Running'}
    $status = (Show-UsbStatus 'Distro' $task $true) -join ' '
    Check ($status -match 'Actualizar.*Pendiente' -and $status -notmatch "PRIVATE|TestPhone|2-5|$requested") 'safe pending status'
    $saved = 'INVENTARIO usbipd timeout reintento=12s'
    Check (((Show-UsbStatus 'Distro' $task $false) -join ' ') -match 'INVENTARIO usbipd timeout reintento=12s') 'safe timeout status'
    $phone.ClientIPAddress = '127.0.0.1'
    $saved = 'CONEXION usbipd exit=7 reintento=6s'
    $status = (Show-UsbStatus 'Distro' $task $false) -join ' '
    Check ($status -match 'CONEXION.*conectado' -and $status -notmatch '127.0.0.1') 'connected status'
    $phone.PersistedGuid = $null
    Check (((Show-UsbStatus 'Distro' $task $false) -join ' ') -match 'Sin dispositivo') 'untrusted device'
    $requested = 'idle'
    Check (((Show-UsbStatus 'Distro' $task $false) -join ' ') -match 'sin sesion') 'idle'
}
Write-Host 'USB retry, permissions and status passed'

& {
    if (!$windowsHost) { $env:SystemRoot = '/fixture' }
    $target = 'C:\fixture path\luchtar.ps1'
    $legacy = Get-UsbAction 'Distro' $target -Legacy
    $action = @{Execute=$legacy.Execute; Arguments=$legacy.Argument}
    $task = @{TaskName='fixture'; Actions=@($action); Principal=@{RunLevel='Limited'; LogonType='Interactive'}}
    $updates = [Collections.Generic.List[object]]::new()
    $inventory = [Collections.Generic.List[string]]::new()
    $running = ''
    function Get-WslText { $running }
    function Sync-UsbInventory($Name) { $inventory.Add($Name) }
    function Invoke-UsbInventoryHint { 'ready' }
    function Invoke-Usbipd { throw 'no attach during update' }
    function Invoke-UsbEntry($Name, $Action) {
        Check ($Name -eq 'Distro' -and $Action -eq 'usb-state') 'read-only migration'
        return $requested
    }
    function New-ScheduledTaskAction($Execute, $Argument) { return @{Execute=$Execute; Arguments=$Argument} }
    function Set-ScheduledTask($TaskName, $TaskPath, $Action) {
        Check ($TaskName -eq 'fixture' -and $TaskPath -eq '\') 'exact task'
        $updates.Add($Action)
    }
    $requested = 'active'
    Expect-Failure { Update-UsbMonitor 'Distro' $task $target } 'Abre Luchtar'
    $running = 'Distro'
    Expect-Failure { Update-UsbMonitor 'Distro' $task $target } 'fin de la sesion'
    $requested = 'idle'
    $task.Principal.RunLevel = 'Highest'
    Expect-Failure { Update-UsbMonitor 'Distro' $task $target } 'ajena'
    $task.Principal.RunLevel = 'Limited'
    $action.Execute = 'foreign.exe'
    Expect-Failure { Update-UsbMonitor 'Distro' $task $target } 'ajena'
    $action.Execute = $legacy.Execute
    Expect-Failure { Update-UsbMonitor 'Otra' $task $target } 'ajena'
    $task.Actions = @($action,$action)
    Expect-Failure { Update-UsbMonitor 'Distro' $task $target } 'ajena'
    $task.Actions = @($action)
    Check (!$inventory.Count) 'no inventory for inactive WSL, busy session or foreign task'
    Update-UsbMonitor 'Distro' $task $target
    $task.Actions = @($updates[0])
    $requested = 'active'
    Expect-Failure { Update-UsbMonitor 'Distro' $task $target } 'fin de la sesion'
    $requested = 'idle'
    Update-UsbMonitor 'Distro' $task $target
    Check (($inventory -join ',') -ceq 'Distro,Distro') 'sync now on legacy and current actions'
    Check ($updates.Count -eq 1 -and $updates[0].Execute -match 'conhost\.exe$' -and
        $updates[0].Arguments -ceq ('--headless "' + $legacy.Execute + '" ' + $legacy.Argument)) 'single headless action'
}
Write-Host 'Legacy action migration passed'

& {
    $mobile = New-UsbFixture
    $list = @($mobile)
    $inputs = @(@{Present=$true; PNPDeviceID='USB\VID_1234&PID_ABCD&MI_02\child'; CompatibleID=@('USB\Class_FF&SubClass_42&Prot_01')})
    $trace = [Collections.Generic.List[string]]::new()
    $consent = 's'
    $gateOpen = $true
    $blocked = $false
    $taskFailure = $false
    $replaceClient = $false
    function Get-CimInstance { return $inputs }
    function Get-PnpDeviceProperty { return @{Data=$mobile.InstanceId} }
    function Get-UsbInventory { return $list }
    function Read-Host { return $consent }
    function Start-IsolatedWsl($Name, $AdbChange) {
        $trace.Add("lock-$AdbChange")
        $bytes = [IO.MemoryStream]::new()
        if ($gateOpen) { $bytes.WriteByte(46); $bytes.Position = 0 }
        $g = [pscustomobject]@{ StandardInput = [IO.MemoryStream]::new()
            StandardOutput = @{ BaseStream = $bytes }; HasExited = $false }
        $g | Add-Member -MemberType ScriptMethod -Name Dispose -Value {
            if ($this.StandardInput.CanWrite) { throw 'lock not released' }
            $this.StandardOutput.BaseStream.Dispose()
        }
        return $g
    }
    function Start-Process($FilePath, $ArgumentList, $Verb, [switch]$PassThru, [switch]$Wait) {
        Check ($FilePath -eq $script:Usbipd -and $Verb -eq 'RunAs' -and $Wait -and $PassThru) 'fixed usbipd elevation'
        Check ($ArgumentList -ceq 'bind --busid 2-5') 'only the approved port'
        $trace.Add('bind')
        $mobile.PersistedGuid = 'shared'
        return @{ExitCode=0}
    }
    function Invoke-Usbipd($Arguments) {
        if ($Arguments -ceq 'attach --wsl Distro --busid 2-5') {
            $mobile.ClientIPAddress = '127.0.0.1'
            $trace.Add('attach')
        } elseif ($Arguments -ceq 'detach --busid 2-5') {
            $mobile.ClientIPAddress = $null
            $trace.Add('detach')
        } else { throw 'Unexpected USB operation' }
    }
    function Invoke-UsbEntry($Name, $Action, $Fingerprint) {
        $trace.Add($Action)
        if ($Action -eq 'usb-enroll') {
            Check ($Fingerprint -ceq (Get-UsbIdentity $mobile)) 'pinned phone'
            if ($replaceClient) { $mobile.ClientIPAddress = 'other' }
        } elseif ($Action -eq 'usb-state') {
            if ($blocked) { return 'busy' }
            return 'idle'
        } elseif ($Action -ne 'usb-revoke') { throw 'Unexpected WSL action' }
    }
    function Register-UsbMonitor { $trace.Add('monitor') }
    function Start-ScheduledTask { if ($taskFailure) { throw 'monitor failure' }; $trace.Add('start') }
    function Sync-UsbInventory { $trace.Add('sync') }
    function Set-UsbFailure { }
    function Unregister-ScheduledTask { $trace.Add('unregister') }
    function Add-Fixture { Invoke-AndroidMenu Distro Registrar $null fixture 'program.ps1' }
    $known = @{TaskName='fixture'; Principal=@{RunLevel='Limited'; LogonType='Interactive'}}
    function Remove-Fixture { Invoke-AndroidMenu Distro Revocar $known fixture 'program.ps1' }

    $inputs += $inputs
    Expect-Failure { Add-Fixture } 'un solo telefono'
    $inputs = @($inputs[0])
    $list += $list
    Expect-Failure { Add-Fixture } 'No hay un telefono'
    $list = @($mobile)
    $mobile.ClientIPAddress = 'other'
    Expect-Failure { Add-Fixture } 'No hay un telefono'
    $mobile.ClientIPAddress = $null
    $consent = 'n'
    Add-Fixture
    Remove-Fixture
    Check (!$trace.Count) 'no USB change on cancel or ambiguity'
    $consent = 's'
    $gateOpen = $false
    Expect-Failure { Add-Fixture } 'ocupado'
    Expect-Failure { Remove-Fixture } 'ocupado'
    Check (($trace -join ',') -ceq 'lock-add,lock-remove') 'pending jobs block both changes'
    $gateOpen = $true
    $mobile.PersistedGuid = $null
    $trace.Clear()
    Add-Fixture
    Check (($trace -join ',') -ceq 'lock-add,bind,attach,usb-enroll,detach,monitor,start,sync') 'return phone to Windows before monitor starts'
    $trace.Clear()
    $blocked = $true
    Expect-Failure { Remove-Fixture } 'sesion USB'
    Check (($trace -join ',') -ceq 'lock-remove,usb-state') 'preserve reservation'
    $blocked = $false
    $trace.Clear()
    Remove-Fixture
    Check (($trace -join ',') -ceq 'lock-remove,usb-state,usb-revoke,unregister') 'no detach, unbind or adb disconnect'
    $trace.Clear()
    $taskFailure = $true
    Expect-Failure { Add-Fixture } 'monitor failure'
    Check (($trace -join ',') -ceq 'lock-add,attach,usb-enroll,detach,monitor,usb-revoke,unregister') 'rollback shared enrollment'
    $trace.Clear()
    $replaceClient = $true
    Expect-Failure { Add-Fixture } 'Cambio el cliente USB'
    Check (($trace -join ',') -ceq 'lock-add,attach,usb-enroll,usb-revoke') 'never detach a replacement client'
    Check ($mobile.ClientIPAddress -ceq 'other') 'other client still connected'
    $trace.Clear()
    $mobile.ClientIPAddress = $null
    $prior = $mobile.Clone()
    $mobile.BusId = '2-6'
    Expect-Failure { Enable-AndroidSharing $prior } 'Cambio el telefono'
    Expect-Failure { Restore-AndroidPhone $prior (Get-UsbIdentity $prior) } 'Cambio el telefono'
    Check (!$trace.Count) 'no switch to different port'
}
Write-Host 'Single-phone menu and Job guard passed'

if ($windowsHost) {
    # Run only a disposable child, using the actual scheduled command line.
    $dir = Join-Path ([IO.Path]::GetTempPath()) ("USB fixture " + [guid]::NewGuid())
    $null = [IO.Directory]::CreateDirectory($dir)
    try {
        $target = Join-Path $dir 'check.ps1'
        [IO.File]::WriteAllText($target, @'
param($AndroidUsb, $Distribution)
$ErrorActionPreference = 'Stop'
Add-Type -Name ConsoleWindow -Namespace Fixture -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("kernel32.dll")] public static extern System.IntPtr GetConsoleWindow();
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool IsWindowVisible(System.IntPtr window);
"@
$visible = [Fixture.ConsoleWindow]::IsWindowVisible([Fixture.ConsoleWindow]::GetConsoleWindow())
[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'result'), "$AndroidUsb $Distribution $visible")
'@)
        $action = Get-UsbAction 'Distro' $target
        $child = Start-Process -FilePath $action.Execute -ArgumentList $action.Argument -PassThru
        try {
            Check ($child.WaitForExit(30000)) 'headless fixture timeout'
            Check ($child.ExitCode -eq 0) 'headless process'
            Check ([IO.File]::ReadAllText((Join-Path $dir 'result')) -ceq 'Vigilar Distro False') 'no visible console'
        } finally { $child.Dispose() }
        Write-Host 'Headless console fixture passed'
    } finally { [IO.Directory]::Delete($dir, $true) }
}
