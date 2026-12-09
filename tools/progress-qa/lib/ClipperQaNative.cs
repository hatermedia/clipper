using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace ClipperQa
{
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct STARTUPINFO
    {
        public int cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public int dwX;
        public int dwY;
        public int dwXSize;
        public int dwYSize;
        public int dwXCountChars;
        public int dwYCountChars;
        public int dwFillAttribute;
        public int dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PROCESS_INFORMATION
    {
        public IntPtr hProcess;
        public IntPtr hThread;
        public int dwProcessId;
        public int dwThreadId;
    }

    public class WindowSnapshot
    {
        public long Hwnd;
        public uint Pid;
        public string ClassName;
        public string Title;
        public bool Visible;
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
        public string[] Texts;
        public string[] ChildClasses;
    }

    public class LaunchedProcess
    {
        public int Pid;
        public IntPtr Handle;
    }

    public static class Native
    {
        public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool EnumWindows(EnumProc cb, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool EnumDesktopWindows(IntPtr desktop, EnumProc cb, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool EnumChildWindows(IntPtr parent, EnumProc cb, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        public static extern int GetWindowTextLengthW(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        public static extern int GetWindowTextW(IntPtr hWnd, StringBuilder text, int max);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        public static extern int GetClassNameW(IntPtr hWnd, StringBuilder text, int max);

        [DllImport("user32.dll")]
        public static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool IsWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);

        [DllImport("user32.dll")]
        public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdc, uint flags);

        [DllImport("user32.dll")]
        public static extern bool PostMessageW(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern IntPtr CreateDesktopW(
            string name, IntPtr device, IntPtr deviceMode, int flags, uint access, IntPtr attributes);

        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool CloseDesktop(IntPtr desktop);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool CreateProcessW(
            string application, StringBuilder commandLine, IntPtr processAttributes, IntPtr threadAttributes,
            bool inheritHandles, uint flags, IntPtr environment, string currentDirectory,
            ref STARTUPINFO startupInfo, out PROCESS_INFORMATION processInformation);

        [DllImport("kernel32.dll")]
        public static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);

        [DllImport("kernel32.dll")]
        public static extern bool GetExitCodeProcess(IntPtr handle, out uint code);

        [DllImport("kernel32.dll")]
        public static extern bool CloseHandle(IntPtr handle);

        private static string ReadText(IntPtr hWnd)
        {
            int length = GetWindowTextLengthW(hWnd);
            if (length <= 0)
            {
                return string.Empty;
            }
            StringBuilder text = new StringBuilder(length + 2);
            GetWindowTextW(hWnd, text, text.Capacity);
            return text.ToString();
        }

        public static string ReadClassName(IntPtr hWnd)
        {
            StringBuilder text = new StringBuilder(256);
            GetClassNameW(hWnd, text, text.Capacity);
            return text.ToString();
        }

        public static IntPtr CreatePrivateDesktop(string name)
        {
            // GENERIC_ALL keeps enumeration, painting and posting allowed.
            IntPtr desktop = CreateDesktopW(name, IntPtr.Zero, IntPtr.Zero, 0, 0x10000000, IntPtr.Zero);
            if (desktop == IntPtr.Zero)
            {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            return desktop;
        }

        public static LaunchedProcess Launch(string exe, string arguments, string desktop, string cwd)
        {
            STARTUPINFO startup = new STARTUPINFO();
            startup.cb = Marshal.SizeOf(typeof(STARTUPINFO));
            if (!string.IsNullOrEmpty(desktop))
            {
                startup.lpDesktop = desktop;
            }
            PROCESS_INFORMATION info;
            StringBuilder commandLine = new StringBuilder(
                "\"" + exe + "\"" + (string.IsNullOrEmpty(arguments) ? string.Empty : " " + arguments));
            if (!CreateProcessW(exe, commandLine, IntPtr.Zero, IntPtr.Zero, false, 0,
                                IntPtr.Zero, cwd, ref startup, out info))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            CloseHandle(info.hThread);
            LaunchedProcess launched = new LaunchedProcess();
            launched.Pid = info.dwProcessId;
            launched.Handle = info.hProcess;
            return launched;
        }

        public static bool HasExited(IntPtr handle)
        {
            return WaitForSingleObject(handle, 0) == 0;
        }

        public static int ExitCode(IntPtr handle)
        {
            uint code;
            GetExitCodeProcess(handle, out code);
            return unchecked((int)code);
        }

        private static string[] CollectChildren(IntPtr hWnd, bool classes)
        {
            List<string> values = new List<string>();
            HashSet<string> seen = new HashSet<string>(StringComparer.Ordinal);
            EnumProc collect = delegate(IntPtr child, IntPtr state)
            {
                string value = classes ? ReadClassName(child) : ReadText(child);
                if (!string.IsNullOrWhiteSpace(value) && seen.Add(value))
                {
                    values.Add(value.Trim());
                }
                return true;
            };
            EnumChildWindows(hWnd, collect, IntPtr.Zero);
            GC.KeepAlive(collect);
            return values.ToArray();
        }

        public static WindowSnapshot Describe(IntPtr hWnd)
        {
            uint owner;
            GetWindowThreadProcessId(hWnd, out owner);
            RECT rect;
            GetWindowRect(hWnd, out rect);
            WindowSnapshot snapshot = new WindowSnapshot();
            snapshot.Hwnd = hWnd.ToInt64();
            snapshot.Pid = owner;
            snapshot.ClassName = ReadClassName(hWnd);
            snapshot.Title = ReadText(hWnd);
            snapshot.Visible = IsWindowVisible(hWnd);
            snapshot.Left = rect.Left;
            snapshot.Top = rect.Top;
            snapshot.Right = rect.Right;
            snapshot.Bottom = rect.Bottom;
            snapshot.Texts = CollectChildren(hWnd, false);
            snapshot.ChildClasses = CollectChildren(hWnd, true);
            return snapshot;
        }

        public static WindowSnapshot[] Snapshot(IntPtr desktop, uint pid)
        {
            List<WindowSnapshot> windows = new List<WindowSnapshot>();
            EnumProc collect = delegate(IntPtr hWnd, IntPtr state)
            {
                uint owner;
                GetWindowThreadProcessId(hWnd, out owner);
                if (owner == pid)
                {
                    windows.Add(Describe(hWnd));
                }
                return true;
            };
            if (desktop != IntPtr.Zero)
            {
                EnumDesktopWindows(desktop, collect, IntPtr.Zero);
            }
            else
            {
                EnumWindows(collect, IntPtr.Zero);
            }
            GC.KeepAlive(collect);
            return windows.ToArray();
        }

        public static bool IsProcessAlive(int pid)
        {
            try
            {
                return System.Diagnostics.Process.GetProcessById(pid) != null;
            }
            catch
            {
                return false;
            }
        }

        private static bool IsGone(IntPtr hWnd, int milliseconds)
        {
            DateTime deadline = DateTime.UtcNow.AddMilliseconds(milliseconds);
            while (DateTime.UtcNow < deadline)
            {
                if (!IsWindow(hWnd)) { return true; }
                Thread.Sleep(25);
            }
            return !IsWindow(hWnd);
        }

        public static string Dismiss(long hwnd)
        {
            IntPtr dialog = new IntPtr(hwnd);
            IntPtr button = IntPtr.Zero;
            EnumProc find = delegate(IntPtr child, IntPtr state)
            {
                if (ReadClassName(child) == "Button")
                {
                    string text = ReadText(child);
                    if (text == "OK" || text == "&OK" || text == "Close" || text == "&Close")
                    {
                        button = child;
                        return false;
                    }
                }
                return true;
            };
            EnumChildWindows(dialog, find, IntPtr.Zero);
            GC.KeepAlive(find);
            if (button != IntPtr.Zero)
            {
                PostMessageW(button, 0x00F5 /* BM_CLICK */, IntPtr.Zero, IntPtr.Zero);
                if (IsGone(dialog, 300)) { return "BM_CLICK"; }
            }
            PostMessageW(dialog, 0x0111 /* WM_COMMAND */, new IntPtr(1), IntPtr.Zero);
            if (IsGone(dialog, 300)) { return "WM_COMMAND_IDOK"; }
            PostMessageW(dialog, 0x0111 /* WM_COMMAND */, new IntPtr(2), IntPtr.Zero);
            if (IsGone(dialog, 300)) { return "WM_COMMAND_IDCANCEL"; }
            PostMessageW(dialog, 0x0010 /* WM_CLOSE */, IntPtr.Zero, IntPtr.Zero);
            if (IsGone(dialog, 600)) { return "WM_CLOSE"; }
            return "unresolved";
        }

        public static bool Capture(long hwnd, string path, out bool nonBlank)
        {
            nonBlank = false;
            IntPtr window = new IntPtr(hwnd);
            RECT rect;
            if (!GetWindowRect(window, out rect))
            {
                return false;
            }
            int width = rect.Right - rect.Left;
            int height = rect.Bottom - rect.Top;
            if (width < 40 || height < 30 || width > 8192 || height > 8192)
            {
                return false;
            }
            using (Bitmap bitmap = new Bitmap(width, height, PixelFormat.Format32bppArgb))
            {
                using (Graphics graphics = Graphics.FromImage(bitmap))
                {
                    IntPtr hdc = graphics.GetHdc();
                    try
                    {
                        PrintWindow(window, hdc, 2 /* PW_RENDERFULLCONTENT */);
                    }
                    finally
                    {
                        graphics.ReleaseHdc(hdc);
                    }
                }
                Rectangle area = new Rectangle(0, 0, width, height);
                BitmapData data = bitmap.LockBits(area, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
                try
                {
                    int stride = Math.Abs(data.Stride);
                    byte[] buffer = new byte[stride * height];
                    Marshal.Copy(data.Scan0, buffer, 0, buffer.Length);
                    HashSet<int> colors = new HashSet<int>();
                    for (int index = 0; index + 3 < buffer.Length; index += 64)
                    {
                        colors.Add(buffer[index] | (buffer[index + 1] << 8) | (buffer[index + 2] << 16));
                        if (colors.Count > 1)
                        {
                            break;
                        }
                    }
                    nonBlank = colors.Count > 1;
                }
                finally
                {
                    bitmap.UnlockBits(data);
                }
                bitmap.Save(path, ImageFormat.Png);
            }
            return true;
        }
    }
}
