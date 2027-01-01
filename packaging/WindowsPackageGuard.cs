using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Principal;
using Microsoft.Win32.SafeHandles;

namespace Hcm.Packaging
{
    // Retain the returned lease through the last read or maintenance write.
    public sealed class WindowsPackageGuard : IDisposable
    {
        private const uint ReadAttributes = 0x80;
        private const uint ReadControl = 0x20000;
        private const uint GenericRead = 0x80000000;
        private const uint ShareRead = 1;
        private const uint ShareWrite = 2;
        private const uint OpenExisting = 3;
        private const uint BackupSemantics = 0x02000000;
        private const uint OpenReparsePoint = 0x00200000;
        private const uint DirectoryAttribute = 0x10;
        private const uint ReparseAttribute = 0x400;
        private const uint InvalidAttributes = 0xffffffff;
        private const int FileNotFound = 2;
        private const int SharingViolation = 32;
        private const string Repair = "Repair HCM using the matching Windows installer before retrying.";
        private readonly List<SafeFileHandle> handles = new List<SafeFileHandle>();

        private WindowsPackageGuard() {}

        public static WindowsPackageGuard Acquire(string directory, bool maintenance)
        {
            string path = Path.GetFullPath(directory);
            string root = Path.GetPathRoot(path);
            if (!String.Equals(path, directory, StringComparison.OrdinalIgnoreCase) ||
                root.Length != 3 || root[1] != ':' || path.Length <= root.Length ||
                path.EndsWith("\\", StringComparison.Ordinal) || path.IndexOf(':', root.Length) >= 0)
            {
                throw new IOException("The HCM package guard location is invalid. " + Repair);
            }

            var lease = new WindowsPackageGuard();
            try
            {
                string ancestor = root;
                foreach (string component in path.Substring(root.Length).Split('\\'))
                {
                    ancestor = Path.Combine(ancestor, component);
                    uint access = ReadAttributes;
                    if (String.Equals(ancestor, path, StringComparison.OrdinalIgnoreCase))
                        access |= ReadControl;
                    lease.Open(ancestor, true, access, ShareRead | ShareWrite);
                }

                SafeFileHandle guard = lease.Open(Path.Combine(path, "package.lock"),
                    false, GenericRead, maintenance ? 0 : ShareRead);
                using (WindowsIdentity identity = WindowsIdentity.GetCurrent())
                {
                    VerifyOwner(lease.handles[lease.handles.Count - 2], identity.User);
                    VerifyOwner(guard, identity.User);
                }

                if (!maintenance)
                {
                    uint attributes = GetFileAttributesW(Path.Combine(path, "package-transaction.json"));
                    if (attributes != InvalidAttributes || Marshal.GetLastWin32Error() != FileNotFound)
                    {
                        throw new IOException("HCM cannot confirm that its package transaction is complete. " + Repair);
                    }
                }
                return lease;
            }
            catch
            {
                lease.Dispose();
                throw;
            }
        }

        private SafeFileHandle Open(string path, bool directory, uint access, uint share)
        {
            SafeFileHandle handle = CreateFileW(path, access, share, IntPtr.Zero,
                OpenExisting, OpenReparsePoint | (directory ? BackupSemantics : 0), IntPtr.Zero);
            int error = Marshal.GetLastWin32Error();
            handles.Add(handle);
            if (handle.IsInvalid && error == SharingViolation)
            {
                throw new IOException("HCM is open or maintenance is in progress. Use Quit in HCM and retry when maintenance is complete.");
            }
            FileInformation info;
            if (handle.IsInvalid || !GetFileInformationByHandle(handle, out info)
                || (info.Attributes & ReparseAttribute) != 0
                || ((info.Attributes & DirectoryAttribute) != 0) != directory
                || (!directory && info.Links != 1))
            {
                throw new IOException("The HCM package guard cannot be verified. " + Repair);
            }
            return handle;
        }

        internal static void VerifyOwner(SafeFileHandle handle, SecurityIdentifier expected)
        {
            const uint FileObject = 1;
            const uint OwnerSecurityInformation = 1;
            IntPtr owner, descriptor;
            uint result = GetSecurityInfo(handle, FileObject, OwnerSecurityInformation,
                out owner, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, out descriptor);
            try
            {
                if (result != 0 || owner == IntPtr.Zero || !expected.Equals(new SecurityIdentifier(owner)))
                {
                    throw new IOException("The HCM package guard belongs to a different account. " + Repair);
                }
            }
            finally
            {
                if (descriptor != IntPtr.Zero)
                    LocalFree(descriptor);
            }
        }

        public void Dispose()
        {
            for (int index = handles.Count - 1; index >= 0; index--)
                handles[index].Dispose();
            handles.Clear();
        }

        [StructLayout(LayoutKind.Sequential)]
        internal struct FileInformation
        {
            public uint Attributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME Creation;
            public System.Runtime.InteropServices.ComTypes.FILETIME Access;
            public System.Runtime.InteropServices.ComTypes.FILETIME Write;
            public uint VolumeSerial, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        internal static extern SafeFileHandle CreateFileW(string path, uint access, uint share,
            IntPtr security, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        internal static extern bool GetFileInformationByHandle(SafeFileHandle handle, out FileInformation info);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern uint GetFileAttributesW(string path);

        [DllImport("advapi32.dll")]
        private static extern uint GetSecurityInfo(SafeFileHandle handle, uint objectType, uint information,
            out IntPtr owner, IntPtr group, IntPtr dacl, IntPtr sacl, out IntPtr descriptor);

        [DllImport("kernel32.dll")]
        private static extern IntPtr LocalFree(IntPtr handle);
    }
}
