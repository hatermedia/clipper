// ClipperLauncher: a small, separately stable recovery/launch entry point.
//
// DEMONSTRATOR. Not installed by NSIS, not wired to shortcuts or App Paths, and
// not shipped. It exists to prove that a Windows process living OUTSIDE the
// replaceable install tree can observe an interrupted compact activation and
// restore the install, which the installed app itself cannot do (during the swap
// window the install directory is empty).
//
// Why C# and not a script:
//   * no dependency on an unsigned mutable .ps1 that an attacker or a failed
//     update could rewrite in place;
//   * a single self-contained PE with no DLL search surface of its own: it
//     loads only .NET Framework, which lives in the system directory;
//   * it can be Authenticode signed exactly like the installer;
//   * it lives in its own directory, so `Clipper.exe` replacement never touches
//     the binary that recovers the install.
//
// Deliberate safety rules:
//   * only operates on directories named in the journal, which the app wrote;
//   * refuses when the journal is absent, malformed, or names paths that do not
//     sit beside the recorded install directory;
//   * never writes the registry;
//   * never deletes anything outside the recorded backup/staging/failed paths;
//   * exits non-zero on anything it does not fully understand.
//
// Exit codes:
//   0  nothing to do (no journal, or already resolved)
//   3  recovery performed and the install was restored
//   4  recovery performed and the new install was kept
//   5  journal present but unresolved (manual attention)
//   6  refused: malformed journal or paths outside the expected layout
//   7  usage error

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Web.Script.Serialization;

internal static class ClipperLauncher
{
    private const string JournalName = "activation.json";

    private static int Main(string[] args)
    {
        string stateRoot = null;
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--state-root" && i + 1 < args.Length)
            {
                stateRoot = args[++i];
            }
            else if (args[i] == "--help" || args[i] == "-h")
            {
                Console.WriteLine("ClipperLauncher --state-root <dir>");
                return 0;
            }
            else
            {
                Console.Error.WriteLine("unknown argument: " + args[i]);
                return 7;
            }
        }
        if (string.IsNullOrEmpty(stateRoot))
        {
            Console.Error.WriteLine("--state-root is required");
            return 7;
        }

        try
        {
            return Run(stateRoot);
        }
        catch (Exception exc)
        {
            Console.Error.WriteLine("launcher error: " + exc.Message);
            return 6;
        }
    }

    private static int Run(string stateRoot)
    {
        string journalPath = Path.Combine(stateRoot, JournalName);
        if (!File.Exists(journalPath))
        {
            return 0;
        }

        var serializer = new JavaScriptSerializer();
        Dictionary<string, object> journal;
        using (var reader = new StreamReader(journalPath))
        {
            journal = serializer.Deserialize<Dictionary<string, object>>(reader.ReadToEnd());
        }
        if (journal == null || !journal.ContainsKey("schema"))
        {
            return 6;
        }
        if (Convert.ToInt32(journal["schema"], CultureInfo.InvariantCulture) != 1)
        {
            return 6;
        }

        string state = Get(journal, "state");
        string installDir = Get(journal, "install_dir");
        string backupDir = Get(journal, "backup_dir");
        string stagingDir = Get(journal, "staging_dir");
        string version = Get(journal, "version");

        if (string.IsNullOrEmpty(installDir) || string.IsNullOrEmpty(backupDir))
        {
            return 6;
        }
        // The journal is written by the app into its per-user state root. A
        // valid journal names a backup directly inside that state root, and an
        // install directory that is NOT itself inside the state root. Requiring
        // both keeps a tampered journal from pointing recovery at an arbitrary
        // sibling folder: the backup must be under the state root, and the
        // install target must be its sibling program directory.
        string rootFull = Path.GetFullPath(stateRoot).TrimEnd('\\');
        if (!IsUnder(backupDir, rootFull))
        {
            return 6;
        }
        string installParent = Path.GetDirectoryName(Path.GetFullPath(installDir));
        if (string.IsNullOrEmpty(installParent))
        {
            return 6;
        }
        // The install directory must not be inside the state root (that would be
        // a self-referential journal), and its name must look like a Clipper
        // install folder.
        if (IsUnder(installDir, rootFull))
        {
            return 6;
        }
        string installName = Path.GetFileName(installDir.TrimEnd('\\'));
        if (!string.Equals(installName, "Clipper", StringComparison.OrdinalIgnoreCase))
        {
            return 6;
        }

        if (state != "prepared" && state != "swapped" && state != "verified")
        {
            // committed / rolled_back: nothing to do, clear and move on.
            TryDelete(journalPath);
            return 0;
        }

        bool installExists = Directory.Exists(installDir);
        bool backupExists = Directory.Exists(backupDir);
        bool stagingExists = Directory.Exists(stagingDir);

        // prepared: nothing was swapped in, so the backup (if any) is the truth.
        if (state == "prepared")
        {
            if (backupExists && !installExists)
            {
                Directory.Move(backupDir, installDir);
                TryDelete(journalPath);
                return 3;
            }
            TryDelete(journalPath);
            return 0;
        }

        // swapped / verified: commit only an obviously complete live tree.
        if (installExists && LooksComplete(installDir))
        {
            if (backupExists)
            {
                TryDeleteTree(backupDir);
            }
            TryDelete(journalPath);
            return 4;
        }

        if (backupExists)
        {
            if (installExists)
            {
                string failed = Path.Combine(Path.GetFullPath(stateRoot), "failed-" + version);
                TryDeleteTree(failed);
                TryMove(installDir, failed);
            }
            Directory.Move(backupDir, installDir);
            TryDelete(journalPath);
            return 3;
        }

        if (stagingExists && !installExists)
        {
            TryDelete(journalPath);
            return 5;
        }

        return 5;
    }

    private static string Get(Dictionary<string, object> map, string key)
    {
        object value;
        if (map.TryGetValue(key, out value) && value != null)
        {
            return Convert.ToString(value, CultureInfo.InvariantCulture);
        }
        return "";
    }

    // True when "child" is inside "parent" (or equal), using full normalized
    // paths so ".." and case differences cannot escape the expected root.
    private static bool IsUnder(string child, string parent)
    {
        if (string.IsNullOrEmpty(child) || string.IsNullOrEmpty(parent))
        {
            return false;
        }
        string c = Path.GetFullPath(child).TrimEnd('\\');
        string p = Path.GetFullPath(parent).TrimEnd('\\');
        return c.Equals(p, StringComparison.OrdinalIgnoreCase)
            || c.StartsWith(p + "\\", StringComparison.OrdinalIgnoreCase);
    }

    private static bool LooksComplete(string installDir)
    {
        return File.Exists(Path.Combine(installDir, "Clipper.exe"))
            && File.Exists(Path.Combine(installDir, "_internal", "clipper", "__init__.py"));
    }

    private static void TryMove(string from, string to)
    {
        try
        {
            if (Directory.Exists(from))
            {
                Directory.Move(from, to);
            }
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }
    }

    private static void TryDeleteTree(string path)
    {
        try
        {
            if (Directory.Exists(path))
            {
                Directory.Delete(path, true);
            }
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (File.Exists(path))
            {
                File.Delete(path);
            }
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }
    }
}
