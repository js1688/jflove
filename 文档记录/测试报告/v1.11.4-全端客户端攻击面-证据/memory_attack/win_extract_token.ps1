$ErrorActionPreference='Stop'
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
public class MemDump {
    [StructLayout(LayoutKind.Sequential)] public struct MBI { public IntPtr Base; public IntPtr AllocBase; public uint AllocProtect; public IntPtr Size; public uint State; public uint Protect; public uint Type; }
    [DllImport("kernel32.dll")] public static extern IntPtr OpenProcess(uint a, bool i, int pid);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] public static extern IntPtr VirtualQueryEx(IntPtr h, IntPtr a, out MBI m, IntPtr l);
    [DllImport("kernel32.dll")] public static extern bool ReadProcessMemory(IntPtr h, IntPtr a, byte[] b, IntPtr s, out IntPtr r);
    public static string FindToken(int pid) {
        IntPtr h = OpenProcess(0x0410, false, pid); if (h == IntPtr.Zero) return "OPENFAIL";
        long addr = 0x10000; string found = null; long total=0;
        var re = new Regex(@"eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}");
        MBI m;
        while (addr < 0x7FFFFFFFFFFF && found == null && total < 400000000) {
            if (VirtualQueryEx(h, new IntPtr(addr), out m, (IntPtr)Marshal.SizeOf(typeof(MBI))) == IntPtr.Zero) break;
            long size = m.Size.ToInt64(); if (size <= 0) break;
            if (m.State == 0x1000 && size <= 256*1024*1024) {
                byte[] buf = new byte[size]; IntPtr rd;
                if (ReadProcessMemory(h, m.Base, buf, new IntPtr(size), out rd) && rd.ToInt64() > 0) {
                    total += rd.ToInt64(); string s = Encoding.ASCII.GetString(buf, 0, (int)rd.ToInt64());
                    var mm = re.Match(s);
                    if (mm.Success) found = mm.Value;
                }
            }
            addr += size;
        }
        CloseHandle(h);
        return found ?? "NOTFOUND";
    }
}
"@
$p = Get-Process JFLove -ErrorAction Stop | Select-Object -First 1
$t = [MemDump]::FindToken($p.Id)
Set-Content -Path 'C:\jf\win_mem_token.txt' -Value $t -Encoding ASCII
Write-Output ("TOKENLEN " + $t.Length)
