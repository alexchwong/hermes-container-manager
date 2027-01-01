using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

namespace Hcm.Packaging
{
    internal static class WindowsDesktopEntry
    {
        [STAThread]
        private static int Main()
        {
            const string title = "Hermes Container Manager";
            try
            {
                string localData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string guard = Path.Combine(localData, "hermes-container-manager", "package-state");
                using (WindowsPackageGuard.Acquire(guard, false))
                {
                    string root = Path.Combine(localData, "Programs", title);
                    var start = new ProcessStartInfo(Path.Combine(root, "electron.exe"),
                        "\"" + Path.Combine(root, "desktop") + "\"")
                    {
                        WorkingDirectory = root,
                        UseShellExecute = false,
                        CreateNoWindow = true,
                    };
                    using (Process host = Process.Start(start))
                    {
                        if (host == null)
                            throw new IOException("The native HCM host did not start.");
                        host.WaitForExit();
                        return host.ExitCode;
                    }
                }
            }
            catch (IOException error)
            {
                MessageBoxW(IntPtr.Zero, error.Message, title, 0x10);
            }
            catch (System.ComponentModel.Win32Exception)
            {
                MessageBoxW(IntPtr.Zero, "HCM could not start. Repair it with the matching Windows installer and retry.", title, 0x10);
            }
            return 1;
        }

        [DllImport("user32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int MessageBoxW(IntPtr window, string message, string title, uint type);
    }
}
