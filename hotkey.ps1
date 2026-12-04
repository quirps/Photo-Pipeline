$ErrorActionPreference = "Stop"
$Log = Join-Path $PSScriptRoot "hotkey.log"
$Uninstall = Join-Path $PSScriptRoot "uninstall.ps1"

"[" + (Get-Date -Format o) + "] hotkey agent started" | Out-File -Append -Encoding utf8 $Log

try {
    Add-Type -TypeDefinition @"
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;

public static class HotkeyRunner
{
    [DllImport("user32.dll")]
    private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll")]
    private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

    [DllImport("user32.dll")]
    private static extern int GetMessage(out MSG lpMsg, IntPtr hWnd, uint wMsgFilterMin, uint wMsgFilterMax);

    [StructLayout(LayoutKind.Sequential)]
    private struct POINT
    {
        public int X;
        public int Y;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MSG
    {
        public IntPtr hwnd;
        public uint message;
        public IntPtr wParam;
        public IntPtr lParam;
        public uint time;
        public POINT pt;
    }

    public static int Run(string script)
    {
        const uint MOD_ALT = 0x0001;
        const uint MOD_CONTROL = 0x0002;
        const uint MOD_SHIFT = 0x0004;
        const uint VK_X = 0x58;

        if (!RegisterHotKey(IntPtr.Zero, 1, MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_X))
        {
            return 0;
        }

        try
        {
            MSG msg;
            int result;
            while ((result = GetMessage(out msg, IntPtr.Zero, 0, 0)) > 0)
            {
                if (msg.message == 0x0312)
                {
                    Process.Start(new ProcessStartInfo(
                        "powershell.exe",
                        "-NoProfile -ExecutionPolicy Bypass -File \"" + script + "\"")
                    {
                        CreateNoWindow = true,
                        UseShellExecute = false
                    });
                    break;
                }
            }
        }
        finally
        {
            UnregisterHotKey(IntPtr.Zero, 1);
        }

        return 1;
    }
}
"@

    $result = [HotkeyRunner]::Run($Uninstall)
    if ($result -eq 0) {
        "[" + (Get-Date -Format o) + "] Ctrl+Alt+Shift+X is unavailable. Another program owns that chord." | Out-File -Append -Encoding utf8 $Log
    }
} catch {
    ("[" + (Get-Date -Format o) + "] " + ($_ | Out-String)) | Out-File -Append -Encoding utf8 $Log
}
