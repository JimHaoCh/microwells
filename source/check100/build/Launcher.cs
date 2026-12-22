using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("Microwell Check Viewer 1.0.0 Win")]
[assembly: AssemblyProduct("Microwell Check Viewer")]
[assembly: AssemblyDescription("Microwell Check Viewer for Windows, release 1.0.0 (Win)")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]
[assembly: AssemblyInformationalVersion("1.0.0+win1")]

internal static class Launcher
{
    const string Title = "Microwell Check Viewer 1.0.0 Win";
    const string Runtime = @"payload\runtime\MicrowellFlow.exe";
    static readonly Assembly Package = Assembly.GetExecutingAssembly();

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool IsWow64Process2(IntPtr process, out ushort guest, out ushort native);

    static string Architecture()
    {
        try
        {
            ushort guest, native;
            if (!IsWow64Process2(new IntPtr(-1), out guest, out native))
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            switch (native)
            {
                case 0xAA64: return "arm64";
                case 0x8664: return "x64";
                case 0x014C: return "x86";
                default: throw new PlatformNotSupportedException("無法辨識 Windows 處理器架構。");
            }
        }
        catch (EntryPointNotFoundException)
        {
            return Environment.Is64BitOperatingSystem ? "x64" : "x86";
        }
    }

    // Verify the entire tree, including unexpected modules and links, before launching Python.
    static void VerifyTree(string folder, Dictionary<string, byte[]> expected, HashAlgorithm hash)
    {
        if ((File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0)
            throw new InvalidDataException(folder);
        foreach (string path in Directory.EnumerateFileSystemEntries(folder))
        {
            var attributes = File.GetAttributes(path);
            if ((attributes & FileAttributes.ReparsePoint) != 0) throw new InvalidDataException(path);
            if ((attributes & FileAttributes.Directory) != 0)
            {
                VerifyTree(path, expected, hash);
                continue;
            }
            byte[] match;
            using (var input = File.OpenRead(path))
                if (!expected.TryGetValue(path, out match) || !hash.ComputeHash(input).SequenceEqual(match))
                    throw new InvalidDataException(path);
            expected.Remove(path);
        }
    }

    static void Prepare(string folder, string[] archives, bool unpack)
    {
        var expected = new Dictionary<string, byte[]>(StringComparer.OrdinalIgnoreCase);
        using (var hash = SHA256.Create())
        {
            foreach (string name in archives)
            using (var stream = Package.GetManifestResourceStream(name))
            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
            foreach (var entry in zip.Entries)
            {
                string relative = entry.FullName.Replace('/', '\\');
                if (relative.EndsWith("\\")) continue;
                string path = Path.GetFullPath(Path.Combine(folder, relative));
                if (relative.Contains(":") || Path.IsPathRooted(relative) ||
                    relative.Split('\\').Any(part => part == "" || part == "." || part == "..") ||
                    (relative.StartsWith(@"payload\vendor\", StringComparison.OrdinalIgnoreCase) &&
                     (name != "common.zip" ||
                     (!(relative.StartsWith(@"payload\vendor\serial\", StringComparison.Ordinal) &&
                        relative.EndsWith(".py", StringComparison.Ordinal)) &&
                      !relative.StartsWith(@"payload\vendor\pyserial-3.5.dist-info\", StringComparison.Ordinal)))) ||
                    relative.EndsWith(".pyc", StringComparison.OrdinalIgnoreCase) ||
                    relative.EndsWith(".pyo", StringComparison.OrdinalIgnoreCase) ||
                    !path.StartsWith(folder + "\\", StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException(relative);
                using (var input = entry.Open()) expected.Add(path, hash.ComputeHash(input));
                if (!unpack) continue;
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (var input = entry.Open())
                using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                    input.CopyTo(output);
            }
            if (!expected.ContainsKey(Path.Combine(folder, Runtime)) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\runtime\python314._pth")) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\runtime\tkinter\dialog.py")) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\runtime\tkinter\constants.py")) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\check\diagnostic_package_member_list.json")) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\check\diagnostics_readonly-notice_100.txt")) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\app\desktop\__init__.py")) ||
                !expected.ContainsKey(Path.Combine(folder, @"payload\app\desktop\__main__.py")))
                throw new InvalidDataException("缺少程式入口或執行環境。");
            VerifyTree(folder, expected, hash);
            if (expected.Count != 0) throw new InvalidDataException("程式檔案不完整。");
        }
    }

    static string Resolve(string report, string arch, string checkFolder)
    {
        string[] archives = { "common.zip", arch + ".zip" };
        foreach (string name in archives)
            if (!Package.GetManifestResourceNames().Contains(name))
                throw new PlatformNotSupportedException("此版本缺少 " + name + "，請確認 Windows 架構。");
        string parent = report == null
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", Title)
            : Path.Combine(Path.GetDirectoryName(report), checkFolder);
        Directory.CreateDirectory(parent);
        string build = arch + "-" + Package.ManifestModule.ModuleVersionId.ToString("N");
        // Preserve damaged or older copies and publish a complete replacement alongside them.
        for (int i = 0; i < 16; i++)
        {
            string root = Path.Combine(parent, i == 0 ? build : build + "-" + i);
            if (Directory.Exists(root))
            {
                try { Prepare(root, archives, false); }
                catch (InvalidDataException) { continue; }
                return root;
            }
            string staging = Path.Combine(parent, "tmp-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(staging);
            try
            {
                Prepare(staging, archives, true);
                try { Directory.Move(staging, root); }
                catch (IOException)
                {
                    if (!Directory.Exists(root)) throw;
                    Prepare(root, archives, false);  // Another launcher published the same build.
                }
                return root;
            }
            finally
            {
                if (Directory.Exists(staging) && Path.GetDirectoryName(staging) == parent &&
                    (File.GetAttributes(staging) & FileAttributes.ReparsePoint) == 0)
                    Directory.Delete(staging, true);
            }
        }
        throw new InvalidDataException("程式目錄完整性檢查失敗。請檢查 " + parent);
    }

    [STAThread]
    static int Main(string[] args)
    {
        // Production desktop rejects every command-line argument.
        // Legacy QA invocations use separate state paths and cannot start the desktop.
        bool check = args.Length > 0;
        bool stack = check && args[0] == "--check-hardware-stack";
        if (check && !stack && args[0] != "--smoke" && args[0] != "/smoke" &&
            args[0] != "/--smoke") return 2;
        string checkFolder = stack ? "mc100-stack" : "mc100-smoke";
        string report = null;
        try
        {
            string arch = Architecture();
            if (check)
            {
                if ((args.Length != 2 && args.Length != 3) || !Path.IsPathRooted(args[1]) ||
                    !args[1].EndsWith(".json", StringComparison.OrdinalIgnoreCase)) return 2;
                if (args.Length == 3)
                {
                    arch = args[2].ToLowerInvariant();
                    if (arch != "arm64" && arch != "x64" && arch != "x86") return 2;
                }
                report = Path.GetFullPath(args[1]);
                // Never mistake a previous report for the result of this run.
                if (File.Exists(report)) return 2;
                Directory.CreateDirectory(Path.GetDirectoryName(report));
            }
            string exe = Path.Combine(Resolve(report, arch, checkFolder), Runtime);
            var start = new ProcessStartInfo(exe, "-B -m desktop")
            {
                WorkingDirectory = Path.GetDirectoryName(exe),
                UseShellExecute = false
            };
            // The embedded interpreter also uses an isolated ._pth file.
            start.EnvironmentVariables.Remove("PYTHONHOME");
            start.EnvironmentVariables.Remove("PYTHONPATH");
            if (check)
            {
                start.Arguments += (stack ? " --check-hardware-stack \"" : " --smoke \"") + report + "\"";
                string scratch = Path.Combine(Path.GetDirectoryName(report), checkFolder, "state-" + arch);
                Directory.CreateDirectory(scratch);
                start.EnvironmentVariables["LOCALAPPDATA"] = scratch;
                start.EnvironmentVariables["APPDATA"] = scratch;
                start.EnvironmentVariables["TMP"] = scratch;
                start.EnvironmentVariables["TEMP"] = scratch;
            }
            using (var child = Process.Start(start))
            {
                if (!check) return 0;
                child.WaitForExit();
                if (!File.Exists(report))
                    throw new IOException("Check report missing. Exit code " + child.ExitCode);
                return child.ExitCode;
            }
        }
        catch (Exception error)
        {
            if (!check) MessageBox.Show(error.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            else if (report != null)
            {
                try
                {
                    string detail = String.Concat(error.ToString().Select(c => "\\u" + ((int)c).ToString("X4")));
                    File.WriteAllText(report, "{\"status\":\"failed\",\"error\":\"" + detail + "\"}", new UTF8Encoding(false));
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            return 1;
        }
    }
}
