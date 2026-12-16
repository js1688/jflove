$ErrorActionPreference = 'Stop'
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public class MemScan {
    [StructLayout(LayoutKind.Sequential)]
    public struct MEMORY_BASIC_INFORMATION {
        public IntPtr BaseAddress;
        public IntPtr AllocationBase;
        public uint AllocationProtect;
        public IntPtr RegionSize;
        public uint State;
        public uint Protect;
        public uint Type;
    }
    [DllImport("kernel32.dll")]
    public static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")]
    public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")]
    public static extern IntPtr VirtualQueryEx(IntPtr h, IntPtr addr, out MEMORY_BASIC_INFORMATION mbi, IntPtr len);
    [DllImport("kernel32.dll")]
    public static extern bool ReadProcessMemory(IntPtr h, IntPtr addr, byte[] buf, IntPtr size, out IntPtr read);
    public static int Scan(int pid, string needle, int maxBytes) {
        byte[] nd = Encoding.ASCII.GetBytes(needle);
        IntPtr h = OpenProcess(0x0410, false, pid);
        if (h == IntPtr.Zero) { Console.WriteLine("OPEN FAIL"); return -1; }
        long addr = 0x10000; int hits = 0; long total = 0;
        MEMORY_BASIC_INFORMATION mbi;
        while (addr < 0x7FFFFFFFFFFF && total < maxBytes) {
            if (VirtualQueryEx(h, new IntPtr(addr), out mbi, (IntPtr)Marshal.SizeOf(typeof(MEMORY_BASIC_INFORMATION))) == IntPtr.Zero) break;
            long size = mbi.RegionSize.ToInt64();
            if (size <= 0) break;
            bool readable = (mbi.State == 0x1000) && ((mbi.Protect & 0x02) != 0 || (mbi.Protect & 0x04) != 0 || (mbi.Protect & 0x08) != 0 || (mbi.Protect & 0x20) != 0 || (mbi.Protect & 0x40) != 0 || (mbi.Protect & 0x80) != 0);
            if (readable && size <= 512L*1024*1024) {
                byte[] buf = new byte[size];
                IntPtr rd;
                if (ReadProcessMemory(h, mbi.BaseAddress, buf, new IntPtr(size), out rd) && rd.ToInt64() > 0) {
                    int n = (int)rd.ToInt64(); total += n;
                    string s = Encoding.ASCII.GetString(buf, 0, n);
                    int idx = 0;
                    while ((idx = s.IndexOf(needle, idx, StringComparison.Ordinal)) >= 0) { hits++; idx += needle.Length;
                        Console.WriteLine("HIT " + (mbi.BaseAddress.ToInt64() + idx) + " " + needle + " ctx=" + s.Substring(Math.Max(0,idx-40), Math.Min(120, s.Length-Math.Max(0,idx-40))).Replace("\n"," ").Replace("\r"," "));
                    }
                }
            }
            addr += size;
        }
        CloseHandle(h);
        Console.WriteLine("TOTAL_BYTES " + total + " HITS " + hits);
        return hits;
    }
}
"@
$p = Get-Process JFLove -ErrorAction Stop | Select-Object -First 1
Write-Output ("PID " + $p.Id)
[MemScan]::Scan($p.Id, "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9", 300000000) | Out-Null
[MemScan]::Scan($p.Id, "Vm@Test1234", 300000000) | Out-Null
