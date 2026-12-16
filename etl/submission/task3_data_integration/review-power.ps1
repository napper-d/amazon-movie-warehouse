# Process-scoped power requests, independent of PowerShell's current OS thread.
if(-not ('ReviewPowerLease' -as [type])){
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
public sealed class ReviewPowerLease : IDisposable {
 [StructLayout(LayoutKind.Explicit, Size=32)] struct Reason {
  [FieldOffset(0)] public uint Version;
  [FieldOffset(4)] public uint Flags;
  [FieldOffset(8)] public IntPtr Text;
 }
 [StructLayout(LayoutKind.Sequential)] public struct Supply {
  public byte ACLineStatus, BatteryFlag, BatteryLifePercent, SystemStatusFlag;
  public uint BatteryLifeTime, BatteryFullLifeTime;
 }
 [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr PowerCreateRequest(ref Reason reason);
 [DllImport("kernel32.dll", SetLastError=true)] static extern bool PowerSetRequest(IntPtr h, int type);
 [DllImport("kernel32.dll", SetLastError=true)] static extern bool PowerClearRequest(IntPtr h, int type);
 [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
 [DllImport("kernel32.dll", SetLastError=true)] static extern bool GetSystemPowerStatus(out Supply status);
 IntPtr handle=IntPtr.Zero; bool system, execution;
 public bool SystemRequired { get { return system; } }
 public bool ExecutionRequired { get { return execution; } }
 public static int ACStatus() { Supply s; return GetSystemPowerStatus(out s) ? s.ACLineStatus : 255; }
 public ReviewPowerLease() {
  IntPtr text=Marshal.StringToHGlobalUni("HW1 review ETL: preserve system and execution until the job window exits");
  try { Reason r=new Reason { Version=0, Flags=1, Text=text };handle=PowerCreateRequest(ref r); }
  finally { Marshal.FreeHGlobal(text); }
  if(handle==IntPtr.Zero || handle==new IntPtr(-1)) { handle=IntPtr.Zero;throw new Win32Exception(Marshal.GetLastWin32Error()); }
  try {
   if(!PowerSetRequest(handle,1)) throw new Win32Exception(Marshal.GetLastWin32Error()); system=true;
   if(!PowerSetRequest(handle,3)) throw new Win32Exception(Marshal.GetLastWin32Error()); execution=true;
  } catch { Dispose();throw; }
 }
 public void Dispose() {
  if(handle==IntPtr.Zero) return;
  if(execution) PowerClearRequest(handle,3);
  if(system) PowerClearRequest(handle,1);
  CloseHandle(handle);handle=IntPtr.Zero;system=false;execution=false;
 }
}
'@
}
