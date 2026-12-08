// ClipperLauncher: minimal, rollback-only recovery for an interrupted swap.
//
// DEMONSTRATOR. Not installed by NSIS, not wired to shortcuts or App Paths, and
// never shipped. It proves that a process outside the replaceable install tree
// can restore a known-good install after an interruption, without trusting a
// mutable journal to authorize destructive work.
//
// Security model (defensive only)
// -------------------------------
// The journal is treated as untrusted input. It can never, on its own, cause a
// delete, a commit, or a swap into an arbitrary location:
//
//   * ROLLBACK ONLY. There is no commit path. The launcher never adopts a new
//     tree and never discards the previous one to make room for one.
//   * NO RECURSIVE DELETES. There is no recursive delete anywhere in this file.
//     The only mutations are Directory.Move of a backup into an empty install
//     path, and Directory.Move of an incomplete tree into a retained
//     quarantine directory inside the transaction root.
//   * TRUST ANCHORS ARE ARGUMENTS, NOT JOURNAL FIELDS. The install directory and
//     transaction root come from the provisioned caller. The journal may only
//     name a backup that lives inside that transaction root, and its recorded
//     install path must equal the supplied one exactly.
//   * PROVENANCE. A backup is only used when it contains the Clipper payload
//     markers and a BUILD_INFO naming a version. A folder with a matching name
//     is not evidence.
//   * REPARSE DEFENCE. Reparse points (junctions/symlinks) are refused on every
//     path that is read or moved, so a link cannot redirect a move.
//   * READ-ONLY ON THE JOURNAL. The launcher never edits or deletes the journal.
//     A resolved transaction simply becomes a no-op on the next run.
//
// Exit codes:
//   0  nothing to do (no journal, already resolved, or install already healthy)
//   3  rollback performed: the previous install was restored
//   5  unresolved: manual attention required, nothing was changed
//   6  refused: malformed journal, unsafe path, reparse point, or bad provenance
//   7  usage error

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Web.Script.Serialization;

internal static class ClipperLauncher
{
    private const string JournalName = "activation.json";
    // Only these journal states describe work the launcher may roll back.
    private static readonly string[] RollbackStates = { "prepared", "swapped", "verified" };

    private static int Main(string[] args)
    {
        string installDir = null;
        string transactionRoot = null;

        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--install-dir" && i + 1 < args.Length)
            {
                installDir = args[++i];
            }
            else if (args[i] == "--transaction-root" && i + 1 < args.Length)
            {
                transactionRoot = args[++i];
            }
            else if (args[i] == "--help" || args[i] == "-h")
            {
                Console.WriteLine("ClipperLauncher --install-dir <dir> --transaction-root <dir>");
                return 0;
            }
            else
            {
                Console.Error.WriteLine("unknown argument: " + args[i]);
                return 7;
            }
        }

        if (string.IsNullOrEmpty(installDir) || string.IsNullOrEmpty(transactionRoot))
        {
            Console.Error.WriteLine("--install-dir and --transaction-root are required");
            return 7;
        }

        try
        {
            return Run(installDir, transactionRoot);
        }
        catch (Exception exc)
        {
            Console.Error.WriteLine("launcher error: " + exc.Message);
            return 6;
        }
    }

    private static int Run(string installDirArg, string transactionRootArg)
    {
        string installDir;
        string transactionRoot;
        try
        {
            installDir = Path.GetFullPath(installDirArg).TrimEnd('\\');
            transactionRoot = Path.GetFullPath(transactionRootArg).TrimEnd('\\');
        }
        catch (Exception)
        {
            return 6;
        }

        // The install directory must look like a Clipper program folder. The path
        // itself is provisioned by the caller, but the name check catches a
        // caller mistake before anything is read.
        if (!string.Equals(Path.GetFileName(installDir), "Clipper", StringComparison.OrdinalIgnoreCase))
        {
            return 6;
        }
        // The two anchors must be distinct and must not nest.
        if (IsUnder(installDir, transactionRoot) || IsUnder(transactionRoot, installDir))
        {
            return 6;
        }
        // The install anchor must be a real program folder location. A missing
        // parent means the provisioned path is wrong; refuse rather than create
        // directories on a guess.
        string installParent = Path.GetDirectoryName(installDir);
        if (string.IsNullOrEmpty(installParent) || !Directory.Exists(installParent))
        {
            return 6;
        }
        // Reparse points on the anchors would let a move escape its real location.
        if (HasReparse(installDir) || HasReparse(transactionRoot) || HasReparse(installParent))
        {
            return 6;
        }

        string journalPath = Path.Combine(transactionRoot, JournalName);
        if (!File.Exists(journalPath))
        {
            return 0;
        }
        if (HasReparse(journalPath))
        {
            return 6;
        }

        Dictionary<string, object> journal;
        try
        {
            var serializer = new JavaScriptSerializer();
            using (var reader = new StreamReader(journalPath))
            {
                journal = serializer.Deserialize<Dictionary<string, object>>(reader.ReadToEnd());
            }
        }
        catch (Exception)
        {
            return 6;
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
        string journalInstall = Get(journal, "install_dir");
        string backupDir = Get(journal, "backup_dir");
        string version = Get(journal, "version");

        // States outside the rollback set mean the transaction already finished.
        // Nothing is changed and the journal is left for the app to clean up.
        if (Array.IndexOf(RollbackStates, state) < 0)
        {
            return 0;
        }

        // The journal's recorded install path must be exactly the provisioned one.
        // A mismatch means the journal and the anchor disagree; do not guess.
        if (!SamePath(journalInstall, installDir))
        {
            return 6;
        }
        if (string.IsNullOrEmpty(backupDir) || string.IsNullOrEmpty(version))
        {
            return 6;
        }
        if (!IsSafeVersionToken(version))
        {
            return 6;
        }

        string backup;
        try
        {
            backup = Path.GetFullPath(backupDir).TrimEnd('\\');
        }
        catch (Exception)
        {
            return 6;
        }
        // The journal may only name a backup inside the transaction root, and it
        // must be exactly one level below it (transactionRoot\backup-<token>).
        if (!IsUnder(backup, transactionRoot) || SamePath(backup, transactionRoot))
        {
            return 6;
        }
        if (Path.GetDirectoryName(backup) == null
            || !SamePath(Path.GetDirectoryName(backup), transactionRoot))
        {
            return 6;
        }
        if (HasReparse(backup))
        {
            return 6;
        }

        bool installExists = Directory.Exists(installDir);
        bool backupExists = Directory.Exists(backup);

        // A healthy install needs no recovery. Leave both trees exactly as they are.
        if (installExists && LooksLikeCompleteInstall(installDir))
        {
            return 0;
        }

        // Nothing to restore from: report, change nothing.
        if (!backupExists)
        {
            return installExists ? 5 : 5;
        }

        // The backup must carry real payload provenance before it can be used.
        if (!LooksLikeCompleteInstall(backup))
        {
            return 6;
        }

        if (!installExists)
        {
            // The window this exists for: the install path is empty and the
            // known-good tree is in the transaction root. Restore by moving.
            Directory.Move(backup, installDir);
            return 3;
        }

        // The install path holds something incomplete. Do not delete it: move it
        // aside into a retained quarantine directory, then restore the backup.
        string quarantine = Path.Combine(transactionRoot, "retained-" + version);
        if (Directory.Exists(quarantine) || File.Exists(quarantine) || HasReparse(quarantine))
        {
            // Refuse rather than overwrite retained data or guess at a new name.
            return 5;
        }
        Directory.Move(installDir, quarantine);
        Directory.Move(backup, installDir);
        return 3;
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

    private static bool SamePath(string a, string b)
    {
        if (string.IsNullOrEmpty(a) || string.IsNullOrEmpty(b))
        {
            return false;
        }
        try
        {
            string fa = Path.GetFullPath(a).TrimEnd('\\');
            string fb = Path.GetFullPath(b).TrimEnd('\\');
            return string.Equals(fa, fb, StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception)
        {
            return false;
        }
    }

    private static bool IsUnder(string child, string parent)
    {
        if (string.IsNullOrEmpty(child) || string.IsNullOrEmpty(parent))
        {
            return false;
        }
        try
        {
            string c = Path.GetFullPath(child).TrimEnd('\\');
            string p = Path.GetFullPath(parent).TrimEnd('\\');
            return c.StartsWith(p + "\\", StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception)
        {
            return false;
        }
    }

    private static bool HasReparse(string path)
    {
        try
        {
            if (string.IsNullOrEmpty(path))
            {
                return false;
            }
            if (!Directory.Exists(path) && !File.Exists(path))
            {
                return false;
            }
            FileAttributes attrs = File.GetAttributes(path);
            return (attrs & FileAttributes.ReparsePoint) == FileAttributes.ReparsePoint;
        }
        catch (Exception)
        {
            return false;
        }
    }

    // Provenance: a real Clipper payload has the executable, the package marker,
    // and a BUILD_INFO naming a version. A bare folder name is not evidence.
    private static bool LooksLikeCompleteInstall(string dir)
    {
        try
        {
            if (!Directory.Exists(dir))
            {
                return false;
            }
            if (!File.Exists(Path.Combine(dir, "Clipper.exe")))
            {
                return false;
            }
            if (!File.Exists(Path.Combine(dir, "_internal", "clipper", "__init__.py")))
            {
                return false;
            }
            string info = Path.Combine(dir, "BUILD_INFO.txt");
            if (!File.Exists(info))
            {
                return false;
            }
            using (var reader = new StreamReader(info))
            {
                string line = reader.ReadLine();
                return line != null
                    && line.StartsWith("Clipper ", StringComparison.OrdinalIgnoreCase)
                    && line.Length > "Clipper ".Length;
            }
        }
        catch (Exception)
        {
            return false;
        }
    }

    private static bool IsSafeVersionToken(string value)
    {
        if (string.IsNullOrEmpty(value) || value.Length > 64)
        {
            return false;
        }
        foreach (char c in value)
        {
            bool ok = (c >= '0' && c <= '9')
                || (c >= 'A' && c <= 'Z')
                || (c >= 'a' && c <= 'z')
                || c == '.' || c == '-' || c == '_';
            if (!ok)
            {
                return false;
            }
        }
        return true;
    }
}
