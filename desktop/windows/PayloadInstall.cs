using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Threading;
using Microsoft.Win32.SafeHandles;

internal sealed class LaunchFailure : Exception
{
    internal readonly string Code;

    internal LaunchFailure(string code, string message) : base(message)
    {
        Code = code;
    }
}

internal static class InstallFiles
{
    internal static string FileSystemPath(string path)
    {
        // Use Win32 extended-length paths for file I/O after logical paths have been checked.
        if (path.StartsWith("\\\\?\\", StringComparison.Ordinal)) return path;
        if (path.StartsWith("\\\\", StringComparison.Ordinal)) return "\\\\?\\UNC\\" + path.Substring(2);
        return "\\\\?\\" + path;
    }

    internal static FileAttributes? Attributes(string path)
    {
        try { return File.GetAttributes(FileSystemPath(path)); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
    }

    internal static void EnsureDirectory(string path)
    {
        var parent = Path.GetDirectoryName(path);
        if (parent != null) EnsureDirectory(parent);
        var attributes = Attributes(path);
        if (attributes == null)
        {
            Directory.CreateDirectory(FileSystemPath(path));
            attributes = File.GetAttributes(FileSystemPath(path));
        }
        if ((attributes & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != FileAttributes.Directory)
            throw UnsafePath();
    }

    internal static void CheckFile(SafeFileHandle handle)
    {
        FileInformation info;
        if (!GetFileInformationByHandle(handle, out info)) throw new IOException();
        if (info.Links != 1 || (info.Attributes & (FileAttributes.ReparsePoint | FileAttributes.Directory)) != 0)
            throw UnsafePath();
    }

    internal static FileStream OpenRegular(string path)
    {
        var ioPath = FileSystemPath(path);
        var attributes = File.GetAttributes(ioPath);
        if ((attributes & (FileAttributes.ReparsePoint | FileAttributes.Directory)) != 0) throw UnsafePath();
        var file = new FileStream(ioPath, FileMode.Open, FileAccess.Read, FileShare.Read);
        try
        {
            CheckFile(file.SafeFileHandle);
            return file;
        }
        catch
        {
            file.Dispose();
            throw;
        }
    }

    internal static FileStream OpenPackage(string path)
    {
        var ioPath = FileSystemPath(path);
        var attributes = File.GetAttributes(ioPath);
        if ((attributes & FileAttributes.Directory) != 0) throw UnsafePath();
        if ((attributes & FileAttributes.ReparsePoint) != 0)
        {
            // An offline OneDrive placeholder is hydrated when it is read. Name-surrogate
            // reparse points (symbolic links and junctions) are refused.
            AttributeTag tag;
            using (var handle = CreateFile(ioPath, 0, 7, IntPtr.Zero, 3, 0x00200000, IntPtr.Zero))
            {
                if (handle.IsInvalid || !GetFileInformationByHandleEx(handle, 9, out tag, 8) ||
                    (tag.Tag & 0xffff0fff) != 0x9000001a) throw UnsafePath();
            }
        }
        return new FileStream(ioPath, FileMode.Open, FileAccess.Read, FileShare.Read);
    }

    internal static void Commit(string staged, string destination)
    {
        if (Attributes(destination) != null)
        {
            using (OpenRegular(destination)) { }
            File.Replace(FileSystemPath(staged), FileSystemPath(destination), null);
        }
        else File.Move(FileSystemPath(staged), FileSystemPath(destination));
    }

    internal static LaunchFailure UnsafePath()
    {
        return new LaunchFailure("unsafe_path", "Обнаружена ссылка или недопустимый путь. Проверьте папку приложения и распакуйте новую копию дистрибутива.");
    }

    internal static void DiscardStagedFile(string path)
    {
        try { File.Delete(FileSystemPath(path)); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct FileInformation
    {
        internal FileAttributes Attributes;
        internal System.Runtime.InteropServices.ComTypes.FILETIME Created;
        internal System.Runtime.InteropServices.ComTypes.FILETIME Accessed;
        internal System.Runtime.InteropServices.ComTypes.FILETIME Written;
        internal uint VolumeSerial;
        internal uint SizeHigh;
        internal uint SizeLow;
        internal uint Links;
        internal uint IndexHigh;
        internal uint IndexLow;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(SafeFileHandle file, out FileInformation information);

    [StructLayout(LayoutKind.Sequential)]
    private struct AttributeTag
    {
        internal FileAttributes Attributes;
        internal uint Tag;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr security,
        uint creation, uint flags, IntPtr template);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandleEx(SafeFileHandle file, uint infoClass, out AttributeTag info, uint size);
}

internal sealed class InstallResult
{
    internal int Installed;
    internal int Matching;
}

internal static class PayloadInstall
{
    private sealed class PackageFile
    {
        internal readonly ZipArchiveEntry Entry;
        internal readonly string Destination;

        internal PackageFile(ZipArchiveEntry entry, string destination)
        {
            Entry = entry;
            Destination = destination;
        }
    }

    private static readonly HashSet<string> ProtectedNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
    {
        "projects", ".env", ".cache", ".npm", ".npm-cache", ".pytest_cache", "__pycache__", ".git"
    };

    private static readonly HashSet<string> DeviceNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
    {
        "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9", "COM¹", "COM²", "COM³",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9", "LPT¹", "LPT²", "LPT³"
    };

    private static readonly string[] RequiredFiles =
    {
        "runtime/python/python.exe", "runtime/node/node.exe", "scripts/desktop_runtime.py", "web/index.html", "desktop-build-sha.txt"
    };

    internal static InstallResult Run(string package, string app, IProgress<int> progress, CancellationToken cancel)
    {
        if (InstallFiles.Attributes(package) == null)
            throw new LaunchFailure("package_missing", "Рядом с Content Factory.exe нужен файл payload.zip. Распакуйте весь дистрибутив в одну папку.");

        using (var source = InstallFiles.OpenPackage(package))
        {
            var hash = BitConverter.ToString(Hash(source, cancel)).Replace("-", "");
            if (!String.Equals(hash, PayloadIdentity.Sha256, StringComparison.OrdinalIgnoreCase))
                throw new LaunchFailure("package_checksum", "Архив приложения повреждён или взят из другой версии. Распакуйте полный дистрибутив заново.");
            source.Position = 0;
            using (var zip = new ZipArchive(source, ZipArchiveMode.Read))
            {
                var files = ReadIndex(zip, app, cancel);
                InstallFiles.EnsureDirectory(app);
                return ApplyFiles(files, app, progress, cancel);
            }
        }
    }

    private static List<PackageFile> ReadIndex(ZipArchive zip, string app, CancellationToken cancel)
    {
        var files = new List<PackageFile>();
        var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var filePaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var root = Path.GetFullPath(app) + Path.DirectorySeparatorChar;
        foreach (var entry in zip.Entries)
        {
            cancel.ThrowIfCancellationRequested();
            var directory = entry.FullName.EndsWith("/", StringComparison.Ordinal);
            var relative = directory ? entry.FullName.Substring(0, entry.FullName.Length - 1) : entry.FullName;
            var unixType = (entry.ExternalAttributes >> 16) & 0xf000;
            if ((!directory && unixType != 0 && unixType != 0x8000) ||
                (directory && (entry.Length != 0 || (unixType != 0 && unixType != 0x4000))) ||
                (entry.ExternalAttributes & (int)FileAttributes.ReparsePoint) != 0)
                throw InstallFiles.UnsafePath();

            var dependency = relative.StartsWith("runtime/node/node_modules/", StringComparison.OrdinalIgnoreCase) ||
                relative.StartsWith("montage/node_modules/", StringComparison.OrdinalIgnoreCase);
            foreach (var part in relative.Split('/')) ValidateSegment(part, dependency);
            if (!paths.Add(relative) || (directory ? filePaths.Contains(relative) : directories.Contains(relative)))
                throw InstallFiles.UnsafePath();
            for (var slash = relative.IndexOf('/'); slash >= 0; slash = relative.IndexOf('/', slash + 1))
            {
                var ancestor = relative.Substring(0, slash);
                if (filePaths.Contains(ancestor)) throw InstallFiles.UnsafePath();
                directories.Add(ancestor);
            }
            if (directory)
            {
                directories.Add(relative);
                continue;
            }
            filePaths.Add(relative);
            var destination = Path.GetFullPath(Path.Combine(app, relative.Replace('/', Path.DirectorySeparatorChar)));
            if (!destination.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw InstallFiles.UnsafePath();
            files.Add(new PackageFile(entry, destination));
        }

        foreach (var name in RequiredFiles)
            if (!filePaths.Contains(name))
                throw new LaunchFailure("package_incomplete", "В архиве нет всех компонентов приложения. Скачайте полный дистрибутив заново.");
        return files;
    }

    private static void ValidateSegment(string part, bool dependency)
    {
        if (part.Length == 0 || part.Length > 255 || part.EndsWith(".", StringComparison.Ordinal) ||
            part.EndsWith(" ", StringComparison.Ordinal) || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
            ProtectedNames.Contains(part) || (!dependency && (part.Equals("cache", StringComparison.OrdinalIgnoreCase) ||
            part.Equals("caches", StringComparison.OrdinalIgnoreCase))) || (part.StartsWith(".env.", StringComparison.OrdinalIgnoreCase) &&
            !String.Equals(part, ".env.example", StringComparison.OrdinalIgnoreCase)) ||
            DeviceNames.Contains(part.Split('.')[0].TrimEnd(' ')))
            throw InstallFiles.UnsafePath();
    }

    private static InstallResult ApplyFiles(List<PackageFile> files, string app, IProgress<int> progress, CancellationToken cancel)
    {
        var result = new InstallResult();
        var lastProgress = -1;
        foreach (var file in files)
        {
            cancel.ThrowIfCancellationRequested();
            var percentage = 100 * (result.Installed + result.Matching) / files.Count;
            if (percentage != lastProgress) progress.Report(percentage);
            lastProgress = percentage;

            var parent = Path.GetDirectoryName(file.Destination);
            InstallFiles.EnsureDirectory(parent);
            if (Matches(file, cancel))
            {
                result.Matching++;
                continue;
            }
            // Keep staging names short even for files deep inside bundled Node modules.
            var staged = Path.Combine(app, ".cf-install-" + Guid.NewGuid().ToString("N") + ".tmp");
            var created = false;
            try
            {
                using (var target = new FileStream(InstallFiles.FileSystemPath(staged), FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    created = true;
                    using (var source = file.Entry.Open()) Copy(source, target, cancel);
                    if (target.Length != file.Entry.Length) throw new InvalidDataException();
                    target.Flush(true);
                }
                cancel.ThrowIfCancellationRequested();
                InstallFiles.Commit(staged, file.Destination);
                result.Installed++;
            }
            finally { if (created) InstallFiles.DiscardStagedFile(staged); }
        }
        progress.Report(100);
        return result;
    }

    private static bool Matches(PackageFile file, CancellationToken cancel)
    {
        if (InstallFiles.Attributes(file.Destination) == null) return false;
        using (var local = InstallFiles.OpenRegular(file.Destination))
        {
            if (local.Length != file.Entry.Length) return false;
            using (var staged = file.Entry.Open())
            {
                var expected = Hash(staged, cancel);
                var actual = Hash(local, cancel);
                for (var i = 0; i < actual.Length; i++)
                    if (actual[i] != expected[i]) return false;
                return true;
            }
        }
    }

    private static byte[] Hash(Stream stream, CancellationToken cancel)
    {
        using (var sha = SHA256.Create())
        {
            var buffer = new byte[64 * 1024];
            int count;
            while ((count = stream.Read(buffer, 0, buffer.Length)) != 0)
            {
                cancel.ThrowIfCancellationRequested();
                sha.TransformBlock(buffer, 0, count, buffer, 0);
            }
            sha.TransformFinalBlock(buffer, 0, 0);
            return sha.Hash;
        }
    }

    private static void Copy(Stream source, Stream destination, CancellationToken cancel)
    {
        var buffer = new byte[64 * 1024];
        int count;
        while ((count = source.Read(buffer, 0, buffer.Length)) != 0)
        {
            cancel.ThrowIfCancellationRequested();
            destination.Write(buffer, 0, count);
        }
    }
}
