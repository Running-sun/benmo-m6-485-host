using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

static class Program
{
    static string AppDir()
    {
        try { return Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location); }
        catch { return Directory.GetCurrentDirectory(); }
    }

    // 优先同目录的 m6_host.py；否则找 02_上位机\m6_host.py（项目根目录放 exe 时用）
    static string FindScript(string dir)
    {
        string[] cands = new string[] {
            Path.Combine(dir, "m6_host.py"),
            Path.Combine(dir, @"02_上位机\m6_host.py"),
            Path.Combine(dir, @"..\02_上位机\m6_host.py")
        };
        foreach (string c in cands)
        {
            try { if (File.Exists(c)) return Path.GetFullPath(c); } catch { }
        }
        return null;
    }

    static string FindPython()
    {
        string[] fixedCands = new string[] {
            @"D:\Anaconda3-2024.02-1\pythonw.exe",
            @"D:\Anaconda3-2024.02-1\python.exe",
            @"C:\Anaconda3\pythonw.exe",
            @"C:\Python311\pythonw.exe"
        };
        foreach (string c in fixedCands)
        {
            try { if (File.Exists(c)) return c; } catch { }
        }

        string path = Environment.GetEnvironmentVariable("PATH");
        string[] names = new string[] { "pythonw.exe", "python.exe" };
        if (path != null)
        {
            string[] dirs = path.Split(';');
            foreach (string name in names)
            {
                foreach (string d0 in dirs)
                {
                    string d = d0.Trim().Trim('"');
                    if (d.Length == 0) continue;
                    try
                    {
                        string p = Path.Combine(d, name);
                        if (File.Exists(p)) return p;
                    }
                    catch { }
                }
            }
        }
        return null;
    }

    static void Note(string text)
    {
        try
        {
            File.WriteAllText(Path.Combine(AppDir(), "启动自检.txt"), text);
        }
        catch { }
    }

    [STAThread]
    static int Main(string[] args)
    {
        string dir = AppDir();
        string script = FindScript(dir);
        string py = FindPython();

        bool check = Array.IndexOf(args, "--check") >= 0;
        bool probe = Array.IndexOf(args, "--probe") >= 0;

        if (check)
        {
            Note("exe目录=" + dir + "\r\n脚本=" + (script == null ? "(未找到)" : script) +
                 "\r\nPython=" + (py == null ? "(未找到)" : py) + "\r\n");
            return script == null ? 2 : (py == null ? 3 : 0);
        }

        if (script == null || py == null)
        {
            MessageBox.Show(
                script == null
                    ? "找不到 m6_host.py。\n\n请把本 exe 放在 m6_host.py 同一文件夹，\n或放在项目根目录（会自动找 02_上位机\\m6_host.py）。\n\n当前目录：\n" + dir
                    : "找不到 Python。\n\n已尝试：Anaconda3-2024.02-1、PATH 里的 python。\n请安装 Python 3.8+ 或告知我实际路径。",
                "本末 M6 上位机", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return script == null ? 2 : 3;
        }

        ProcessStartInfo psi = new ProcessStartInfo();
        psi.FileName = py;
        psi.Arguments = probe
            ? "-c \"import serial,sys; sys.exit(0)\""
            : "\"" + script + "\"";
        psi.WorkingDirectory = Path.GetDirectoryName(script);
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;

        try
        {
            Process p = Process.Start(psi);
            if (p == null) throw new Exception("Process.Start 返回 null");
            if (probe)
            {
                p.WaitForExit(20000);
                return p.HasExited ? p.ExitCode : 9;
            }
            return 0;
        }
        catch (Exception e)
        {
            if (probe) Note("probe失败: " + e.Message);
            else MessageBox.Show("启动失败：\n\n" + e.Message, "本末 M6 上位机",
                                 MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 4;
        }
    }
}
