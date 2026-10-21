// Windows policyHelper launcher for Claude Code (repo-settings).
//
// Claude Code requires policyHelper.path to be an .exe on Windows and runs it with no
// arguments. This launcher reads launcher.cfg next to itself (line 1: python.exe,
// line 2: helper script; relative paths resolve against the launcher's folder), runs
// the script and passes its stdout, stderr and exit code straight through. Any error
// exits non-zero, which makes Claude Code refuse to start (fail-closed).
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

class CrgPolicyHelper
{
    static int Main()
    {
        try
        {
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            string[] cfg = File.ReadAllLines(Path.Combine(dir, "launcher.cfg"));
            string python = Path.GetFullPath(Path.Combine(dir, cfg[0].Trim()));
            string script = Path.GetFullPath(Path.Combine(dir, cfg[1].Trim()));
            var psi = new ProcessStartInfo(python, "-I \"" + script + "\"");
            psi.UseShellExecute = false;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.WorkingDirectory = dir;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

            using (var p = Process.Start(psi))
            {
                var err = p.StandardError.ReadToEndAsync();
                string output = p.StandardOutput.ReadToEnd();
                p.WaitForExit();
                Write(Console.OpenStandardOutput(), output);
                Write(Console.OpenStandardError(), err.Result);
                return p.ExitCode;
            }
        }
        catch (Exception e)
        {
            Write(Console.OpenStandardError(), "crg-policy-helper launcher failed: " + e.Message);
            return 3;
        }
    }

    static void Write(Stream s, string text)
    {
        byte[] b = new UTF8Encoding(false).GetBytes(text);
        s.Write(b, 0, b.Length);
        s.Flush();
    }
}
