using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace Hcm.Packaging
{
    internal static class WindowsNativeOutput
    {
        private const uint ReadAttributes = 0x80, ReadControl = 0x20000, Delete = 0x10000;
        private const uint GenericRead = 0x80000000, GenericWrite = 0x40000000;
        private const uint ShareReadWrite = 3, CreateNew = 1, OpenExisting = 3;
        private const uint DirectoryAttribute = 0x10, ReparseAttribute = 0x400;
        private const uint OpenReparsePoint = 0x00200000, BackupSemantics = 0x02000000;
        private const uint WriteThrough = 0x80000000, Hidden = 2, Normal = 128, PersistentAcls = 8;
        private const int FileBasicInfo = 0, FileRenameInfo = 3, FileDispositionInfo = 4;
        private const uint Pipe = 3;
        private static readonly Encoding Utf8 = new UTF8Encoding(false, true);

        internal static int Run(bool inspect)
        {
            if (GetFileType(GetStdHandle(-10)) != Pipe || GetFileType(GetStdHandle(-11)) != Pipe) return 1;
            using (Stream input = Console.OpenStandardInput())
            using (var output = new StreamWriter(Console.OpenStandardOutput(), Utf8) { AutoFlush = true })
            {
                string result;
                string stage = "read-header";
                try
                {
                    string[] fields = ReadLine(input, 16384).Split('\t');
                    if (fields.Length != (inspect ? 1 : 3)) throw new IOException();
                    string destination = LocalPath(Utf8.GetString(Convert.FromBase64String(fields[0])));
                    stage = "verify-parent";
                    using (var identity = WindowsIdentity.GetCurrent())
                    using (var parent = new ParentLease(Path.GetDirectoryName(destination), identity.User))
                    {
                        if (inspect)
                        {
                            if (input.ReadByte() != -1) throw new IOException();
                            output.WriteLine("{\"status\":\"ready\",\"parent\":\"" + parent.Id + "\"}");
                            return 0;
                        }
                        long length;
                        stage = "verify-header";
                        if (fields[1] != parent.Id || !Int64.TryParse(fields[2], NumberStyles.None,
                            CultureInfo.InvariantCulture, out length) || length < 0) throw new IOException();
                        stage = "publish";
                        result = Publish(input, destination, parent, identity.User, length);
                    }
                }
                catch (Exception error)
                {
                    if (!(error is IOException || error is ArgumentException || error is UnauthorizedAccessException ||
                          error is FormatException || error is NotSupportedException || error is CryptographicException)) throw;
                    Trace(stage, error.HResult & 0xffff);
                    result = "refused";
                }
                if (result.StartsWith("saved:", StringComparison.Ordinal))
                {
                    output.WriteLine("{\"status\":\"saved\",\"digest\":\"" + result.Substring(6) + "\"}");
                    return 0;
                }
                output.WriteLine("{\"status\":\"" + result + "\"}");
                return 1;
            }
        }

        internal static int ReadBackupKey()
        {
            if (GetFileType(GetStdHandle(-10)) != Pipe || GetFileType(GetStdHandle(-11)) != Pipe) return 1;
            try
            {
                using (Stream input = Console.OpenStandardInput())
                using (Stream output = Console.OpenStandardOutput())
                using (var identity = WindowsIdentity.GetCurrent())
                {
                    string path = LocalPath(Utf8.GetString(Convert.FromBase64String(ReadLine(input, 16384))));
                    if (input.ReadByte() != -1) return 1;
                    using (var parent = new ParentLease(Path.GetDirectoryName(path), identity.User, false))
                    using (SafeFileHandle handle = WindowsPackageGuard.CreateFileW(path, GenericRead | ReadControl,
                        1, IntPtr.Zero, OpenExisting, OpenReparsePoint, IntPtr.Zero))
                    {
                        Identify(handle, false);
                        VerifyPrivateKey(handle, identity.User);
                        using (var file = new FileStream(handle, FileAccess.Read))
                        {
                            long size = file.Length;
                            if (size < 1 || size > 1024) return 1;
                            var bytes = new byte[(int)size];
                            try
                            {
                                int offset = 0;
                                while (offset < bytes.Length)
                                {
                                    int count = file.Read(bytes, offset, bytes.Length - offset);
                                    if (count == 0) return 1;
                                    offset += count;
                                }
                                if (file.ReadByte() != -1) return 1;
                                output.Write(bytes, 0, bytes.Length);
                                output.Flush();
                            }
                            finally { Array.Clear(bytes, 0, bytes.Length); }
                        }
                    }
                }
                return 0;
            }
            catch (Exception error)
            {
                if (!(error is IOException || error is ArgumentException || error is UnauthorizedAccessException ||
                      error is FormatException || error is NotSupportedException)) throw;
                return 1;
            }
        }

        private static void VerifyPrivateKey(SafeFileHandle handle, SecurityIdentifier owner)
        {
            const uint ownerAndDacl = 5;
            IntPtr actualOwner, acl, descriptor;
            uint status = GetSecurityInfo(handle, 1, ownerAndDacl, out actualOwner, IntPtr.Zero,
                                          out acl, IntPtr.Zero, out descriptor);
            try
            {
                if (status != 0 || descriptor == IntPtr.Zero || acl == IntPtr.Zero || actualOwner == IntPtr.Zero ||
                    !owner.Equals(new SecurityIdentifier(actualOwner))) throw new IOException();
                uint length = GetSecurityDescriptorLength(descriptor);
                if (length == 0 || length > 65536) throw new IOException();
                var binary = new byte[(int)length];
                Marshal.Copy(descriptor, binary, 0, binary.Length);
                var security = new RawSecurityDescriptor(binary, 0);
                if (security.DiscretionaryAcl == null) throw new IOException();
                foreach (GenericAce entry in security.DiscretionaryAcl)
                {
                    QualifiedAce ace = entry as QualifiedAce;
                    if (ace == null || (ace.AceQualifier != AceQualifier.AccessDenied &&
                        (ace.AceQualifier != AceQualifier.AccessAllowed || !owner.Equals(ace.SecurityIdentifier))))
                        throw new IOException();
                }
            }
            finally { if (descriptor != IntPtr.Zero) LocalFree(descriptor); }
        }

        private static string LocalPath(string supplied)
        {
            string path = Path.GetFullPath(supplied);
            string root = Path.GetPathRoot(path);
            if (root.Length != 3 || root[1] != ':' || root[2] != '\\' ||
                !String.Equals(path, supplied, StringComparison.OrdinalIgnoreCase) || path.Length <= root.Length)
                throw new IOException();
            foreach (string part in path.Substring(root.Length).Split('\\'))
            {
                string stem = part.Split('.')[0].TrimEnd().ToUpperInvariant();
                if (part.Length == 0 || part != part.TrimEnd(' ', '.') || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                    stem == "CON" || stem == "PRN" || stem == "AUX" || stem == "NUL" ||
                    System.Text.RegularExpressions.Regex.IsMatch(stem, @"\A(?:COM|LPT)[0-9¹²³]\z")) throw new IOException();
            }
            return path;
        }

        private sealed class ParentLease : IDisposable
        {
            private readonly List<SafeFileHandle> handles = new List<SafeFileHandle>();
            internal readonly string PathName;
            internal readonly string Id;
            internal SafeFileHandle Handle { get { return handles[handles.Count - 1]; } }

            internal ParentLease(string path, SecurityIdentifier owner, bool output = true)
            {
                PathName = path;
                string ancestor = Path.GetPathRoot(path);
                try
                {
                    foreach (string part in path.Substring(ancestor.Length).Split('\\'))
                    {
                        if (part.Length != 0) ancestor = Path.Combine(ancestor, part);
                        bool final = String.Equals(ancestor, path, StringComparison.OrdinalIgnoreCase);
                        uint access = ReadAttributes | (final && output ? ReadControl | GenericWrite : 0);
                        SafeFileHandle handle = WindowsPackageGuard.CreateFileW(ancestor, access, ShareReadWrite,
                            IntPtr.Zero, OpenExisting, OpenReparsePoint | BackupSemantics, IntPtr.Zero);
                        handles.Add(handle);
                        Identify(handle, true);
                    }
                    if (output) WindowsPackageGuard.VerifyOwner(Handle, owner);
                    const int capacity = 32;
                    var filesystem = new StringBuilder(capacity);
                    uint serial, maximum, capabilities;
                    if (!GetVolumeInformationByHandleW(Handle, null, 0, out serial, out maximum, out capabilities, filesystem, capacity)
                        || (capabilities & PersistentAcls) == 0 || filesystem.ToString() != "NTFS") throw new IOException();
                    Id = Identify(Handle, true);
                }
                catch { Dispose(); throw; }
            }

            public void Dispose()
            {
                for (int i = handles.Count - 1; i >= 0; i--) handles[i].Dispose();
                handles.Clear();
            }
        }

        private static string Identify(SafeFileHandle handle, bool directory)
        {
            WindowsPackageGuard.FileInformation info;
            if (handle.IsInvalid || !WindowsPackageGuard.GetFileInformationByHandle(handle, out info) ||
                (info.Attributes & ReparseAttribute) != 0 || ((info.Attributes & DirectoryAttribute) != 0) != directory ||
                (!directory && info.Links != 1)) throw new IOException();
            return String.Format(CultureInfo.InvariantCulture, "{0}:{1}:{2}", info.VolumeSerial, info.IndexHigh, info.IndexLow);
        }

        private static SafeFileHandle CreateStage(string path, SecurityIdentifier owner)
        {
            IntPtr descriptor;
            uint size;
            string acl = "O:" + owner.Value + "D:P(A;;FA;;;" + owner.Value + ")";
            if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(acl, 1, out descriptor, out size)) throw new IOException();
            IntPtr pointer = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(SecurityAttributes)));
            try
            {
                var attributes = new SecurityAttributes { Length = Marshal.SizeOf(typeof(SecurityAttributes)), Descriptor = descriptor };
                Marshal.StructureToPtr(attributes, pointer, false);
                return WindowsPackageGuard.CreateFileW(path, GenericRead | GenericWrite | Delete | ReadControl, 0,
                    pointer, CreateNew, OpenReparsePoint | WriteThrough | Hidden, IntPtr.Zero);
            }
            finally { Marshal.FreeHGlobal(pointer); LocalFree(descriptor); }
        }

        private static string Publish(Stream input, string destination, ParentLease parent, SecurityIdentifier owner, long length)
        {
            if (File.Exists(destination) || Directory.Exists(destination)) return "occupied";
            ulong available, total, free;
            if (!GetDiskFreeSpaceExW(parent.PathName.TrimEnd('\\') + "\\", out available, out total, out free))
            {
                Trace("read-free-space", Marshal.GetLastWin32Error());
                return "refused";
            }
            if (available < (ulong)length) return "refused";
            string temporary = Path.Combine(parent.PathName, ".hcm-save-" + Guid.NewGuid().ToString("N"));
            string stageId = null;
            bool published = false;
            string stage = "open-stage";
            try
            {
                string digest;
                using (SafeFileHandle handle = CreateStage(temporary, owner))
                {
                    if (handle.IsInvalid) Trace(stage, Marshal.GetLastWin32Error());
                    stageId = Identify(handle, false);
                    WindowsPackageGuard.VerifyOwner(handle, owner);
                    stage = "open-stream";
                    using (var file = new FileStream(handle, FileAccess.ReadWrite, 65536, false))
                    {
                        stage = "initialize-digest";
                        using (SHA256 hash = SHA256.Create())
                        {
                            stage = "copy-bytes";
                            var buffer = new byte[65536];
                            long remaining = length;
                            while (remaining > 0)
                            {
                                int count = input.Read(buffer, 0, (int)Math.Min(remaining, buffer.Length));
                                if (count == 0) throw new IOException();
                                file.Write(buffer, 0, count);
                                hash.TransformBlock(buffer, 0, count, buffer, 0);
                                remaining -= count;
                            }
                            hash.TransformFinalBlock(new byte[0], 0, 0);
                            digest = Hex(hash.Hash);
                            if (ReadLine(input, 65) != digest || input.ReadByte() != -1) throw new IOException();
                        }
                        stage = "sync-stage";
                        file.Flush(true);
                        stage = "seek-stage";
                        file.Position = 0;
                        if (file.Length != length) throw new IOException();
                        stage = "verify-digest";
                        using (SHA256 readback = SHA256.Create())
                        {
                            if (Hex(readback.ComputeHash(file)) != digest) throw new IOException();
                        }
                        stage = "verify-stage";
                        if (Identify(handle, false) != stageId || Identify(parent.Handle, true) != parent.Id) throw new IOException();
                        stage = "reveal-stage";
                        Reveal(handle);
                        stage = "rename-stage";
                        int error = Rename(handle, destination);
                        if (error != 0)
                        {
                            Trace(stage, error);
                            if (error == 80 || error == 183 || File.Exists(destination) || Directory.Exists(destination)) return "occupied";
                            throw new IOException();
                        }
                        published = true;
                        stage = "flush-file";
                        file.Flush(true);
                    }
                }
                stage = "verify-target";
                using (SafeFileHandle target = WindowsPackageGuard.CreateFileW(destination, ReadAttributes | ReadControl,
                    ShareReadWrite, IntPtr.Zero, OpenExisting, OpenReparsePoint, IntPtr.Zero))
                {
                    if (Identify(target, false) != stageId) return "uncertain";
                    WindowsPackageGuard.VerifyOwner(target, owner);
                    if (!FlushFileBuffers(parent.Handle))
                    {
                        Trace("flush-directory", Marshal.GetLastWin32Error());
                        return "uncertain";
                    }
                }
                return "saved:" + digest;
            }
            catch (IOException error) { Trace(stage, error.HResult & 0xffff); return published ? "uncertain" : "refused"; }
            catch (UnauthorizedAccessException error) { Trace(stage, error.HResult & 0xffff); return published ? "uncertain" : "refused"; }
            catch (CryptographicException error) { Trace(stage, error.HResult & 0xffff); return published ? "uncertain" : "refused"; }
            catch (ArgumentException error) { Trace(stage, error.HResult & 0xffff); return published ? "uncertain" : "refused"; }
            catch (NotSupportedException error) { Trace(stage, error.HResult & 0xffff); return published ? "uncertain" : "refused"; }
            finally
            {
                if (!published && stageId != null) RemoveStage(temporary, stageId);
            }
        }

        private static void RemoveStage(string path, string identity)
        {
            try
            {
                using (SafeFileHandle handle = WindowsPackageGuard.CreateFileW(path, ReadAttributes | Delete,
                    0, IntPtr.Zero, OpenExisting, OpenReparsePoint, IntPtr.Zero))
                {
                    if (Identify(handle, false) != identity) return;
                    IntPtr disposition = Marshal.AllocHGlobal(1);
                    try
                    {
                        Marshal.WriteByte(disposition, 1);
                        SetFileInformationByHandle(handle, FileDispositionInfo, disposition, 1);
                    }
                    finally { Marshal.FreeHGlobal(disposition); }
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private static void Reveal(SafeFileHandle handle)
        {
            IntPtr data = Marshal.AllocHGlobal(40);
            try
            {
                for (int offset = 0; offset < 40; offset += 4) Marshal.WriteInt32(data, offset, 0);
                Marshal.WriteInt32(data, 32, (int)Normal);
                if (!SetFileInformationByHandle(handle, FileBasicInfo, data, 40)) throw new IOException();
            }
            finally { Marshal.FreeHGlobal(data); }
        }

        private static int Rename(SafeFileHandle handle, string destination)
        {
            byte[] name = Encoding.Unicode.GetBytes(destination);
            int lengthOffset = 2 * IntPtr.Size;
            int nameOffset = lengthOffset + sizeof(int);
            int size = nameOffset + name.Length + sizeof(short);
            IntPtr data = Marshal.AllocHGlobal(size);
            try
            {
                Marshal.WriteIntPtr(data, IntPtr.Zero);
                Marshal.WriteIntPtr(data, IntPtr.Size, IntPtr.Zero);
                Marshal.WriteInt32(data, lengthOffset, name.Length);
                Marshal.Copy(name, 0, IntPtr.Add(data, nameOffset), name.Length);
                Marshal.WriteInt16(data, nameOffset + name.Length, 0);
                return SetFileInformationByHandle(handle, FileRenameInfo, data, size) ? 0 : Marshal.GetLastWin32Error();
            }
            finally { Marshal.FreeHGlobal(data); }
        }

        private static string ReadLine(Stream stream, int limit)
        {
            using (var bytes = new MemoryStream())
            {
                while (bytes.Length < limit)
                {
                    int next = stream.ReadByte();
                    if (next == '\n') return Utf8.GetString(bytes.ToArray());
                    if (next == -1) break;
                    bytes.WriteByte((byte)next);
                }
            }
            throw new IOException();
        }

        private static string Hex(byte[] bytes)
        {
            return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
        }

        private static void Trace(string stage, int code)
        {
            if (Environment.GetEnvironmentVariable("HCM_NATIVE_OUTPUT_DIAGNOSTICS") == "1")
                Console.Error.WriteLine("HCM output: " + stage + " " + code.ToString(CultureInfo.InvariantCulture));
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct SecurityAttributes
        {
            internal int Length;
            internal IntPtr Descriptor;
            internal int InheritHandle;
        }

        [DllImport("kernel32.dll")] private static extern IntPtr GetStdHandle(int handle);
        [DllImport("kernel32.dll")] private static extern uint GetFileType(IntPtr handle);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool FlushFileBuffers(SafeFileHandle handle);
        [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr pointer);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetFileInformationByHandle(SafeFileHandle handle, int informationClass, IntPtr buffer, int size);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern bool GetVolumeInformationByHandleW(SafeFileHandle handle, StringBuilder name, int nameSize,
            out uint serial, out uint maximumLength, out uint flags, StringBuilder filesystem, int filesystemSize);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
        private static extern bool GetDiskFreeSpaceExW(string path, out ulong available, out ulong total, out ulong free);
        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern bool ConvertStringSecurityDescriptorToSecurityDescriptorW(string text, uint version, out IntPtr descriptor, out uint size);
        [DllImport("advapi32.dll")]
        private static extern uint GetSecurityInfo(SafeFileHandle handle, uint type, uint information,
            out IntPtr owner, IntPtr group, out IntPtr dacl, IntPtr sacl, out IntPtr descriptor);
        [DllImport("advapi32.dll")]
        private static extern uint GetSecurityDescriptorLength(IntPtr descriptor);
    }
}
