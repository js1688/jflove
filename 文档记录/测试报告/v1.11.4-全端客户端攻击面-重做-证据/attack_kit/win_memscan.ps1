$ErrorActionPreference = 'Stop'
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
public class MemScan2 {
    [StructLayout(LayoutKind.Sequential)]
    public struct MEMORY_BASIC_INFORMATION {
        public IntPtr BaseAddress; public IntPtr AllocationBase; public uint AllocationProtect;
        public IntPtr RegionSize; public uint State; public uint Protect; public uint Type;
    }
    [DllImport("kernel32.dll")] public static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] public static extern IntPtr VirtualQueryEx(IntPtr h, IntPtr addr, out MEMORY_BASIC_INFORMATION mbi, IntPtr len);
    [DllImport("kernel32.dll")] public static extern bool ReadProcessMemory(IntPtr h, IntPtr addr, byte[] buf, IntPtr size, out IntPtr read);
    public static string Scan(int pid, int maxBytes) {
        IntPtr h = OpenProcess(0x0410, false, pid);
        if (h == IntPtr.Zero) return "OPEN_FAIL";
        Regex rx = new Regex("eyJ[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}");
        long addr = 0x10000; long total = 0; string first = ""; int hits = 0;
        MEMORY_BASIC_INFORMATION mbi;
        while (addr < 0x7FFFFFFFFFFF && total < maxBytes) {
            if (VirtualQueryEx(h, new IntPtr(addr), out mbi, (IntPtr)Marshal.SizeOf(typeof(MEMORY_BASIC_INFORMATION))) == IntPtr.Zero) break;
            long size = mbi.RegionSize.ToInt64(); if (size <= 0) break;
            bool readable = (mbi.State == 0x1000) && ((mbi.Protect & 0x02)!=0 || (mbi.Protect & 0x04)!=0 || (mbi.Protect & 0x08)!=0 || (mbi.Protect & 0x20)!=0 || (mbi.Protect & 0x40)!=0 || (mbi.Protect & 0x80)!=0);
            if (readable && size <= 512L*1024*1024) {
                byte[] buf = new byte[size]; IntPtr rd;
                if (ReadProcessMemory(h, mbi.BaseAddress, buf, new IntPtr(size), out rd) && rd.ToInt64() > 0) {
                    int n = (int)rd.ToInt64(); total += n;
                    string s = Encoding.ASCII.GetString(buf, 0, n);
                    foreach (Match m in rx.Matches(s)) {
                        hits++;
                        if (first == "") first = m.Value;
                    }
                }
            }
            addr += size;
        }
        CloseHandle(h);
        return "TOTAL_BYTES " + total + " HITS " + hits + "\nTOKEN " + first;
    }
}
"@
$p = Get-Process JFLove -ErrorAction Stop | Select-Object -First 1
$r = [MemScan2]::Scan($p.Id, 700000000)
Write-Output ("PID " + $p.Id)
Write-Output $r
$lines = $r -split "`n"
foreach ($l in $lines) { if ($l.StartsWith("TOKEN ") -and $l.Length -gt 7) { Set-Content -Path 'C:\jf\win_mem_token.txt' -Value $l.Substring(6) -Encoding ASCII } }
