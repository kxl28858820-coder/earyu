param(
    [switch]$Once,
    [int]$Interval = 3,
    [ValidateSet('headphone','speaker','')][string]$Target = "",
    [string]$ConfigPath = ""
)

$ErrorActionPreference = 'SilentlyContinue'
$headphoneName = ""
$speakerName = ""
$headphoneId = ""
$speakerId = ""
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrEmpty($ConfigPath)) {
    $ConfigPath = Join-Path $scriptDir "config.json"
}
if (Test-Path -LiteralPath $ConfigPath) {
    try {
        $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $headphoneName = [string]$cfg.headphone_name
        $headphoneId = [string]$cfg.headphone_id
        $speakerName = [string]$cfg.speaker_name
        $speakerId = [string]$cfg.speaker_id
    } catch { }
}
$logFile = Join-Path (Split-Path -Parent $ConfigPath) "AutoSwitch.log"
$debounceCount = 2

if (-not [System.Management.Automation.PSTypeName]'AudioCore'.Type) {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

[ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")]
public class CPolicyConfigClient { }

[ComImport, Guid("F8679F50-850A-41CF-9C72-430F290290C8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPolicyConfig {
    [PreserveSig] int GetMixFormat(string pszDeviceName, IntPtr ppFormat);
    [PreserveSig] int GetDeviceFormat(string pszDeviceName, bool bDefault, IntPtr ppFormat);
    [PreserveSig] int ResetDeviceFormat(string pszDeviceName);
    [PreserveSig] int SetDeviceFormat(string pszDeviceName, IntPtr pEndpointFormat, IntPtr mixFormat);
    [PreserveSig] int GetProcessingPeriod(string pszDeviceName, bool bDefault, IntPtr pmftDefaultPeriod, IntPtr pmftMinimumPeriod);
    [PreserveSig] int SetProcessingPeriod(string pszDeviceName, IntPtr pmftPeriod);
    [PreserveSig] int GetShareMode(string pszDeviceName, IntPtr pMode);
    [PreserveSig] int SetShareMode(string pszDeviceName, IntPtr mode);
    [PreserveSig] int GetPropertyValue(string pszDeviceName, bool bFxStore, IntPtr key, IntPtr pv);
    [PreserveSig] int SetPropertyValue(string pszDeviceName, bool bFxStore, IntPtr key, IntPtr pv);
    [PreserveSig] int SetDefaultEndpoint(string pszDeviceName, int role);
    [PreserveSig] int SetEndpointVisibility(string pszDeviceName, bool bVisible);
}

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
public class MMDeviceEnumeratorComObject { }

[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceEnumerator {
    int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
    int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
}

[Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceCollection {
    int GetCount(out int count);
    int Item(int index, out IMMDevice device);
}

[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDevice {
    int Activate([MarshalAs(UnmanagedType.LPStruct)] Guid iid, int clsCtx, IntPtr activationParams, out IntPtr iface);
    int OpenPropertyStore(int stgmAccess, out IntPtr props);
    int GetId(out IntPtr id);
    int GetState(out int state);
}

public static class AudioCore {
    public static int SwitchTo(string deviceId, int role) {
        IPolicyConfig pc = (IPolicyConfig)new CPolicyConfigClient();
        return pc.SetDefaultEndpoint(deviceId, role);
    }
    public static string GetDefaultDeviceId(int role) {
        IMMDeviceEnumerator e = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
        IMMDevice dev;
        int hr = e.GetDefaultAudioEndpoint(0, role, out dev);
        if (hr != 0) return "";
        IntPtr pid; dev.GetId(out pid);
        return Marshal.PtrToStringUni(pid);
    }
}
"@
}

function Get-HeadphoneConnected {
    $pnp = Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue |
        Where-Object { $_.FriendlyName -eq $headphoneName -and $_.InstanceId -match '\{0\.0\.0\.00000000\}' } |
        Select-Object -First 1
    return ($null -ne $pnp -and $pnp.Status -eq 'OK')
}

function Set-DefaultPlayback([string]$deviceId) {
    if ([string]::IsNullOrEmpty($deviceId)) { return $false }
    $r1 = [AudioCore]::SwitchTo($deviceId, 0)
    $r2 = [AudioCore]::SwitchTo($deviceId, 1)
    return ($r1 -eq 0 -and $r2 -eq 0)
}

function Write-Log([string]$msg) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $msg"
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

# 显式切换模式（由 HID 事件守护调用）
if ($Target -eq 'headphone' -or $Target -eq 'speaker') {
    $targetId = if ($Target -eq 'headphone') { $headphoneId } else { $speakerId }
    $targetName = if ($Target -eq 'headphone') { '耳机' } else { '音箱' }
    if (Set-DefaultPlayback $targetId) {
        Write-Log "显式切换 -> 默认输出已设为 $targetName"
        Write-Output "OK:$targetName"
    } else {
        Write-Log "显式切换失败(目标=$targetName HRESULT非0)"
        Write-Output "FAIL:$targetName"
    }
    exit 0
}

Write-Log "守护脚本启动 v3(PnP轮询兜底) | 轮询=${Interval}s"

$pending = $debounceCount
$switchCount = 0
while ($true) {
    $connected = Get-HeadphoneConnected
    $target = if ($connected) { $headphoneId } else { $speakerId }
    $targetName = if ($connected) { '耳机' } else { '音箱' }
    $currentDefault = [AudioCore]::GetDefaultDeviceId(0)

    if ($currentDefault -eq $target) {
        $pending = 0
    } else {
        $pending++
        if ($pending -ge $debounceCount) {
            $ok = Set-DefaultPlayback $target
            if ($ok) {
                $pending = 0
                $switchCount++
                $stateName = if ($connected) { '检测到耳机已连接' } else { '检测到耳机已断开' }
                Write-Log "$stateName -> 已切换默认输出到 $targetName (第 ${switchCount} 次)"
            } else {
                Write-Log "切换失败(目标=$targetName HRESULT非0)，下轮重试"
                $pending = $debounceCount - 1
            }
        }
    }

    if ($Once) { break }
    Start-Sleep -Seconds $Interval
}
