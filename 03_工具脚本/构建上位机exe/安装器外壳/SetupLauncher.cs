using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

// 外壳：带 requireAdministrator 清单，双击即弹 UAC；
// 内嵌真正的 Inno Setup 安装包，解到 %ProgramData% 后以提升权限运行，
// 这样 Inno 解包用的 %TEMP%（这台机器上指向 D:\TEMP\Temp）也有权限写。
class SetupLauncher
{
    const string RES = "M6SETUP";

    static string Quote(string s)
    {
        return "\"" + s.Replace("\"", "\\\"") + "\"";
    }

    static int Main(string[] args)
    {
        string dir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "BenMoM6Setup");
        string setup = null;
        try
        {
            Directory.CreateDirectory(dir);
            setup = Path.Combine(dir, "setup_inner.exe");
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(RES))
            {
                if (s == null)
                {
                    MessageBox.Show("Inner setup payload is missing.", "Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return 2;
                }
                using (FileStream f = File.Create(setup))
                {
                    byte[] buf = new byte[81920];
                    int n;
                    while ((n = s.Read(buf, 0, buf.Length)) > 0) f.Write(buf, 0, n);
                }
            }

            string quoted = "";
            foreach (string a in args) quoted += (quoted.Length > 0 ? " " : "") + Quote(a);

            var psi = new ProcessStartInfo(setup, quoted);
            psi.UseShellExecute = false;
            using (Process p = Process.Start(psi))
            {
                p.WaitForExit();
                int code = p.ExitCode;
                try { File.Delete(setup); } catch { }
                return code;
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "Setup failed to start", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
