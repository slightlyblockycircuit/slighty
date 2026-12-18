using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace SlightyLauncher
{
    internal static class Program
    {
        private static string TryProbePy(string exe, string args)
        {
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = exe,
                    Arguments = args,
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                };
                using (var p = Process.Start(psi))
                {
                    if (p == null) return null;
                    string line = p.StandardOutput.ReadLine();
                    p.WaitForExit(3500);
                    if (p.ExitCode == 0 && !string.IsNullOrWhiteSpace(line))
                    {
                        string path = line.Trim();
                        if (File.Exists(path)) return path;
                    }
                }
            }
            catch
            {
            }
            return null;
        }

        private static string ResolvePythonW()
        {
            string py =
                TryProbePy("py", "-3.11 -c \"import sys; print(sys.executable)\"") ??
                TryProbePy("py", "-3 -c \"import sys; print(sys.executable if sys.version_info >= (3,11) else '')\"");

            if (py == null)
            {
                py = TryProbePy("python", "-c \"import sys; print(sys.executable if sys.version_info >= (3,11) else '')\"");
            }

            if (py == null)
            {
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
                string[] cands = {
                    Path.Combine(local, "Programs", "Python", "Python311", "pythonw.exe"),
                    Path.Combine(local, "Programs", "Python", "Python312", "pythonw.exe"),
                    Path.Combine(local, "Programs", "Python", "Python313", "pythonw.exe"),
                    Path.Combine(pf, "Python311", "pythonw.exe"),
                    Path.Combine(pf, "Python312", "pythonw.exe"),
                };
                foreach (string c in cands)
                {
                    if (File.Exists(c)) return c;
                }
                return null;
            }

            string pyw = Path.Combine(Path.GetDirectoryName(py) ?? "", "pythonw.exe");
            return File.Exists(pyw) ? pyw : py;
        }

        [STAThread]
        private static int Main(string[] args)
        {
            string appDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            string mainPy = Path.Combine(appDir, "main.py");
            if (!File.Exists(mainPy))
            {
                MessageBox.Show(
                    "Slighty application files are missing from:\n" + appDir + "\n\nPlease re-run SLIGHTY_Setup.exe.",
                    "Slighty",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            string pyw = ResolvePythonW();
            if (string.IsNullOrEmpty(pyw))
            {
                MessageBox.Show(
                    "Python 3.11+ was not found on this PC.\n\nPlease run SLIGHTY_Setup.exe once to configure Python and dependencies.",
                    "Slighty",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                );
                return 1;
            }

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = pyw,
                    Arguments = "\"" + mainPy + "\"",
                    WorkingDirectory = appDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show("Failed to launch Slighty:\n" + ex.Message, "Slighty", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
