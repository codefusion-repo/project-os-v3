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

& {
    $phone = @{InstanceId='USB\VID_1234&PID_ABCD\TestPhone1'; BusId='2-5'; PersistedGuid='fixture'; ClientIPAddress=$null; IsForced=$false}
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
    Update-UsbMonitor 'Distro' $task $target
    $task.Actions = @($updates[0])
    Update-UsbMonitor 'Distro' $task $target
    Check ($updates.Count -eq 1 -and $updates[0].Execute -match 'conhost\.exe$' -and
        $updates[0].Arguments -ceq ('--headless "' + $legacy.Execute + '" ' + $legacy.Argument)) 'single headless action'
}
Write-Host 'Legacy action migration passed'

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
