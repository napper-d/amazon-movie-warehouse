// Minimal winutils.exe replacement for Windows.
// Spark/Hadoop call winutils for chmod/chown/mkdir etc.; we only need it to
// exist and exit 0 so Hadoop's Shell class stops throwing.
// Usage: winutils.exe chmod 755 <path>   -> exit 0
//        winutils.exe --version          -> print version, exit 0
using System;
using System.Runtime.InteropServices;

class WinUtils
{
    [DllImport("kernel32.dll")]
    static extern IntPtr GetConsoleWindow();

    static int Main(string[] args)
    {
        // Swallow every subcommand; Spark only checks the exit code.
        if (args.Length > 0 && args[0] == "--version")
        {
            Console.WriteLine("winutils (stub) 3.3.4");
        }
        return 0;
    }
}
