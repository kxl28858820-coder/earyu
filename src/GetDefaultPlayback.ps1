$ErrorActionPreference = 'SilentlyContinue'
if (-not [System.Management.Automation.PSTypeName]'AudioQueryCore'.Type) {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
public class MMDeviceEnumeratorComObject { }

[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceEnumerator {
    int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
    int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
}

[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDevice {
    int Activate([MarshalAs(UnmanagedType.LPStruct)] Guid iid, int clsCtx, IntPtr activationParams, out IntPtr iface);
    int OpenPropertyStore(int stgmAccess, out IntPtr props);
    int GetId(out IntPtr id);
    int GetState(out int state);
}

public static class AudioQueryCore {
    public static string GetDefaultDeviceId(int role) {
        try {
            IMMDeviceEnumerator e = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
            IMMDevice dev;
            int hr = e.GetDefaultAudioEndpoint(0, role, out dev);
            if (hr != 0) return "";
            IntPtr pid; dev.GetId(out pid);
            return Marshal.PtrToStringUni(pid);
        } catch (Exception) { return ""; }
    }
}
"@
}
Write-Output ([AudioQueryCore]::GetDefaultDeviceId(0))
