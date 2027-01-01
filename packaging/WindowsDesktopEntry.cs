using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

namespace Hcm.Packaging
{
    internal static class WindowsDesktopEntry
    {
        [STAThread]
        private static int Main(string[] args)
        {
            const string title = "Hermes Container Manager";
            bool inspectOutput = args.Length == 1 && args[0] == "--inspect-save-parent";
            bool publishOutput = args.Length == 1 && args[0] == "--publish-store-file";
            bool readBackupKey = args.Length == 1 && args[0] == "--read-backup-key";
            bool privateTransfer = inspectOutput || publishOutput || readBackupKey;
            try
            {
                string selection = "";
                Guid registration;
                const string prefix = "--wsl-registration=";
                if (args.Length != 0 && !privateTransfer)
                {
                    if (args.Length != 1 || !args[0].StartsWith(prefix, StringComparison.Ordinal) ||
                        !Guid.TryParseExact(args[0].Substring(prefix.Length), "D", out registration))
                        throw new IOException("The HCM shortcut has an invalid WSL registration. Open HCM from the Start menu and repair the shortcut.");
                    selection = " " + prefix + registration.ToString("D");
                }
                string localData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string guard = Path.Combine(localData, "hermes-container-manager", "package-state");
                using (WindowsPackageGuard.Acquire(guard, false))
                {
                    if (readBackupKey) return WindowsNativeOutput.ReadBackupKey();
                    if (inspectOutput || publishOutput) return WindowsNativeOutput.Run(inspectOutput);
                    string root = Path.Combine(localData, "Programs", title);
                    var start = new ProcessStartInfo(Path.Combine(root, "electron.exe"),
                        "\"" + Path.Combine(root, "desktop") + "\"" + selection)
                    {
                        WorkingDirectory = root,
                        UseShellExecute = false,
                        CreateNoWindow = true,
                    };
                    start.EnvironmentVariables.Remove("ELECTRON_RUN_AS_NODE");
                    start.EnvironmentVariables.Remove("NODE_OPTIONS");
                    start.EnvironmentVariables.Remove("NODE_PATH");
                    bool diagnostics = Environment.GetEnvironmentVariable("HCM_STARTUP_DIAGNOSTICS") == "1";
                    start.RedirectStandardError = diagnostics;
                    using (Process host = Process.Start(start))
                    {
                        if (host == null)
                            throw new IOException("The native HCM host did not start.");
                        if (diagnostics)
                        {
                            host.ErrorDataReceived += (_, eventArgs) => {
                                const string checkpoint = "HCM startup: ";
                                if (eventArgs.Data != null && eventArgs.Data.StartsWith(checkpoint, StringComparison.Ordinal) &&
                                    System.Text.RegularExpressions.Regex.IsMatch(eventArgs.Data.Substring(checkpoint.Length), @"\A[a-zA-Z ]{1,48}\z"))
                                    Console.Error.WriteLine(eventArgs.Data);
                            };
                            host.BeginErrorReadLine();
                        }
                        host.WaitForExit();
                        return host.ExitCode;
                    }
                }
            }
            catch (IOException error)
            {
                if (privateTransfer) return 1;
                MessageBoxW(IntPtr.Zero, error.Message, title, 0x10);
            }
            catch (System.ComponentModel.Win32Exception)
            {
                if (privateTransfer) return 1;
                MessageBoxW(IntPtr.Zero, "HCM could not start. Repair it with the matching Windows installer and retry.", title, 0x10);
            }
            return 1;
        }

        [DllImport("user32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int MessageBoxW(IntPtr window, string message, string title, uint type);
    }
}
