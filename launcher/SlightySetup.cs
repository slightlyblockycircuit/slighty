using System;
using System.Diagnostics;
using System.IO;
using System.Security.Principal;
using System.Windows.Forms;

namespace SlightySetup
{
    internal static class Program
    {
        private static bool IsAdmin()
        {
            try
            {
                using (var id = WindowsIdentity.GetCurrent())
                {
                    return new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
                }
            }
            catch
            {
                return false;
            }
        }

        private static bool CanWriteProgramFiles(string installDir)
        {
            try
            {
                if (!Directory.Exists(installDir)) return false;
                string probe = Path.Combine(installDir, ".slighty_acl_probe");
                File.WriteAllText(probe, "ok");
                File.Delete(probe);
                return true;
            }
            catch
            {
                return false;
            }
        }

        [STAThread]
        private static int Main(string[] args)
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            string bootstrap = Path.Combine(baseDir, "launcher", "slighty_bootstrap.cmd");
            string appDir = Path.Combine(baseDir, "app");
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string installDir = Path.Combine(string.IsNullOrEmpty(pf) ? @"C:\Program Files" : pf, "Slighty");

            if (!File.Exists(bootstrap) || !File.Exists(Path.Combine(appDir, "main.py")))
            {
                MessageBox.Show(
                    "Missing Slighty installation files next to SLIGHTY_Setup.exe.\n\n" +
                    "Please extract the entire Slighty folder (launcher\\ and app\\) before running Setup.",
                    "Slighty Setup",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            string user = Environment.UserName ?? "";
            bool needElevation = !IsAdmin() && !CanWriteProgramFiles(installDir);

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = "cmd.exe",
                    Arguments = string.Format(
                        "/c \"\"{0}\" \"{1}\" --elevated \"{2}\" --no-launch\"",
                        bootstrap, appDir, user
                    ),
                    WorkingDirectory = baseDir,
                    UseShellExecute = true,
                };
                if (needElevation)
                {
                    psi.Verb = "runas";
                }

                using (var proc = Process.Start(psi))
                {
                    if (proc == null)
                    {
                        MessageBox.Show("Could not start installer.", "Slighty Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        return 1;
                    }
                    proc.WaitForExit();
                    if (proc.ExitCode != 0 && !File.Exists(Path.Combine(installDir, "main.py")))
                    {
                        MessageBox.Show(
                            "Slighty setup did not complete (exit code " + proc.ExitCode + ").",
                            "Slighty Setup",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Warning
                        );
                        return proc.ExitCode;
                    }
                }
            }
            catch (System.ComponentModel.Win32Exception ex)
            {
                if (ex.NativeErrorCode == 1223) // UAC cancelled
                {
                    return 1223;
                }
                MessageBox.Show("Setup failed: " + ex.Message, "Slighty Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }

            // Launch installed Slighty.exe unelevated under the desktop user's token
            string exePath = Path.Combine(installDir, "Slighty.exe");
            if (File.Exists(exePath))
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = exePath,
                    WorkingDirectory = installDir,
                    UseShellExecute = true,
                });
                return 0;
            }

            string fallbackCmd = Path.Combine(baseDir, "SLIGHTY_launch.bat");
            if (File.Exists(fallbackCmd))
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = fallbackCmd,
                    WorkingDirectory = baseDir,
                    UseShellExecute = true,
                });
            }
            return 0;
        }
    }
}
