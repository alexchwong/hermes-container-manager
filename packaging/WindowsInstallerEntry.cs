using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Windows.Forms;

namespace Hcm.Packaging
{
    internal static class WindowsInstallerEntry
    {
        private const string Title = "Hermes Container Manager Setup";

        [STAThread]
        private static int Main(string[] args)
        {
            string explicitRegistration = "";
            Guid selection;
            const string deploy = "/deploy=";
            if (args.Length == 1 && args[0].StartsWith(deploy, StringComparison.Ordinal) &&
                Guid.TryParseExact(args[0].Substring(deploy.Length), "D", out selection))
                explicitRegistration = selection.ToString("D");
            if (args.Length > 1 || (args.Length == 1 && args[0] != "/uninstall" && args[0] != "/repair" &&
                explicitRegistration.Length == 0))
                return 1;
            string operation = args.Length == 0 || explicitRegistration.Length != 0
                ? "install" : args[0] == "/repair" ? "repair" : "remove";
            string staged = null;
            string phase = "verify-package-guard";
            try
            {
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string state = Path.Combine(local, "hermes-container-manager", "package-state");
                EnsureGuard(state, operation);
                using (WindowsIdentity identity = WindowsIdentity.GetCurrent())
                using (WindowsPackageGuard.Acquire(state, true))
                {
                    staged = Path.Combine(state, "installer-" + Guid.NewGuid().ToString("N"));
                    Directory.CreateDirectory(staged);
                    phase = "extract-payload";
                    ReportPhase(state, explicitRegistration, phase);
                    Extract(staged);
                    string runtime = Path.Combine(staged, "runtime");
                    string inventory = Path.Combine(staged, "remove-runtime.txt");
                    if (File.Exists(inventory))
                    {
                        if (operation != "remove") return 1;
                        string installed = Path.Combine(local, "Programs", "Hermes Container Manager");
                        if (!Directory.Exists(installed))
                            throw new IOException("The HCM program folder has already been moved. Run the matching Windows installer with /repair to finish removal.");
                        CopyRemovalRuntime(installed, runtime, inventory);
                    }
                    else CopyRuntime(Path.Combine(staged, "host"), runtime);
                    var start = new ProcessStartInfo(Path.Combine(runtime, "electron.exe"),
                        "\"" + Path.Combine(staged, "controller") + "\"")
                    {
                        WorkingDirectory = staged,
                        UseShellExecute = false,
                        CreateNoWindow = true,
                    };
                    foreach (string name in new[] { "ELECTRON_RUN_AS_NODE", "NODE_OPTIONS", "NODE_PATH" })
                        start.EnvironmentVariables.Remove(name);
                    start.EnvironmentVariables["HCM_INSTALLER_OPERATION"] = operation;
                    start.EnvironmentVariables["HCM_INSTALLER_WINDOWS_SID"] = identity.User.Value;
                    start.EnvironmentVariables["HCM_INSTALLER_EXECUTABLE"] = Assembly.GetExecutingAssembly().Location;
                    start.EnvironmentVariables["HCM_INSTALLER_PACKAGE_STATE"] = state;
                    start.EnvironmentVariables["HCM_INSTALLER_REGISTRATION"] = explicitRegistration;
                    phase = "start-controller";
                    ReportPhase(state, explicitRegistration, phase);
                    using (Process controller = Process.Start(start))
                    {
                        if (controller == null) throw new IOException("The verified installer could not open.");
                        controller.WaitForExit();
                        return controller.ExitCode;
                    }
                }
            }
            catch (IOException error)
            {
                if (explicitRegistration.Length != 0) return BootstrapExitCode(phase);
                MessageBox.Show(error.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            catch (Exception error)
            {
                if (!(error is UnauthorizedAccessException || error is InvalidDataException ||
                      error is System.ComponentModel.Win32Exception)) throw;
                if (explicitRegistration.Length != 0) return BootstrapExitCode(phase);
                MessageBox.Show("The package or its private installation location could not be verified. Use the matching verified Windows installer.", Title);
                return 1;
            }
            finally
            {
                if (staged != null && Directory.Exists(staged))
                {
                    try { Directory.Delete(staged, true); }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
        }


        private static int BootstrapExitCode(string phase)
        {
            switch (phase)
            {
                case "extract-payload": return 3;
                case "start-controller": return 4;
                default: return 2;
            }
        }

        private static void ReportPhase(string state, string explicitRegistration, string phase)
        {
            if (explicitRegistration.Length == 0) return;
            string file = Path.Combine(state, "last-deployment-check.json");
            string temp = Path.Combine(state, "installer-check-" + Guid.NewGuid().ToString("N"));
            try
            {
                using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                using (var writer = new StreamWriter(stream))
                    writer.Write("{\"status\":\"pending\",\"phase\":\"" + phase + "\"}");
                if (File.Exists(file)) File.Replace(temp, file, null);
                else File.Move(temp, file);
            }
            finally
            {
                if (File.Exists(temp)) File.Delete(temp);
            }
        }

        private static void EnsureGuard(string state, string operation)
        {
            if (Directory.Exists(state)) return;
            if (operation != "install")
                throw new IOException("The package guard is missing. Use the matching verified Windows installer.");
            string parent = Path.GetDirectoryName(state);
            for (string ancestor = parent; ancestor != null; ancestor = Path.GetDirectoryName(ancestor))
            {
                if (Directory.Exists(ancestor) && (File.GetAttributes(ancestor) & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("The private package path contains a redirected directory.");
            }
            Directory.CreateDirectory(parent);
            string staged = Path.Combine(parent, ".package-state-" + Guid.NewGuid().ToString("N"));
            using (var identity = WindowsIdentity.GetCurrent())
            {
                var directoryAcl = new DirectorySecurity();
                directoryAcl.SetOwner(identity.User);
                directoryAcl.SetAccessRuleProtection(true, false);
                directoryAcl.AddAccessRule(new FileSystemAccessRule(identity.User, FileSystemRights.FullControl,
                    InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
                Directory.CreateDirectory(staged, directoryAcl);
                try
                {
                    string file = Path.Combine(staged, "package.lock");
                    using (var stream = new FileStream(file, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        stream.Flush(true);
                    var acl = File.GetAccessControl(file);
                    acl.SetOwner(identity.User);
                    File.SetAccessControl(file, acl);
                    Directory.Move(staged, state);
                }
                finally
                {
                    if (Directory.Exists(staged)) Directory.Delete(staged, true);
                }
            }
        }

        private static void Extract(string staged)
        {
            using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("hcm-installer-payload"))
            {
                if (resource == null) throw new InvalidDataException();
                using (var archive = new ZipArchive(resource, ZipArchiveMode.Read))
                {
                    foreach (ZipArchiveEntry member in archive.Entries)
                    {
                        string leaf = member.FullName.Replace('/', '\\');
                        string destination = Path.GetFullPath(Path.Combine(staged, leaf));
                        if (leaf.IndexOf(':') >= 0 || !destination.StartsWith(staged + "\\", StringComparison.OrdinalIgnoreCase) ||
                            Object.Equals(Path.GetFileName(destination), String.Empty))
                            throw new InvalidDataException();
                        Directory.CreateDirectory(Path.GetDirectoryName(destination));
                        using (Stream input = member.Open())
                        using (var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                            input.CopyTo(output);
                    }
                }
            }
        }

        private static void CopyRemovalRuntime(string source, string destination, string inventory)
        {
            using (var sha = System.Security.Cryptography.SHA256.Create())
            {
                foreach (string row in File.ReadLines(inventory))
                {
                    string relative = row.Substring(65).Replace('/', '\\');
                    if (Path.IsPathRooted(relative) || relative.Contains("..") || relative.Contains(":"))
                        throw new InvalidDataException();
                    string target = Path.Combine(destination, relative);
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    File.Copy(Path.Combine(source, relative), target, false);
                    using (var file = File.OpenRead(target))
                    {
                        string digest = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
                        if (digest != row.Substring(0, 64)) throw new InvalidDataException();
                    }
                }
            }
        }

        private static void CopyRuntime(string source, string destination)
        {
            Directory.CreateDirectory(destination);
            foreach (string file in Directory.EnumerateFiles(source))
                File.Copy(file, Path.Combine(destination, Path.GetFileName(file)), false);
            foreach (string directory in Directory.EnumerateDirectories(source))
            {
                string name = Path.GetFileName(directory);
                if (name != "desktop" && name != "hcm")
                    CopyRuntime(directory, Path.Combine(destination, name));
            }
        }
    }
}
