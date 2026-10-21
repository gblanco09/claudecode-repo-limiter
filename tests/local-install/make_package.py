"""Test-only: assemble the endpoint folder (what the MDM would install) on this machine.

    python tests/local-install/make_package.py [--plain]

Builds tests/local-install/dist/repo-settings/ with the layout of developer/README.md:
the policy files from admin/tools/build.py --out, the helper and guard scripts, the
embeddable Python (tests/local-install/python, which install-test.ps1 downloads) and
crg-policy-helper.exe compiled with the .NET Framework csc.exe that ships with Windows.
CRG_POLICY_DIR builds it from another policy folder (the e2e kit uses it).
In production the MDM package is made by IT; this is only for trying the policyHelper.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DIST = os.path.join(HERE, "dist", "repo-settings")
PYTHON = os.path.join(HERE, "python")
CSC = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
HELPER_DIR = os.path.join(REPO, "helper")


def main():
    plain = "--plain" in sys.argv[1:]
    if not os.path.exists(os.path.join(PYTHON, "python.exe")):
        sys.exit(f"No embeddable Python in {PYTHON}: run install-test.ps1 (it downloads it).")
    if os.path.exists(DIST):
        shutil.rmtree(DIST)
    out = os.path.join(HERE, "dist", "policy-out")
    subprocess.run([sys.executable, "-I", os.path.join(REPO, "admin", "tools", "build.py"), "--out", out]
                   + (["--plain"] if plain else []), check=True)
    os.makedirs(os.path.join(DIST, "helper"))
    os.makedirs(os.path.join(DIST, "policy"))
    for name in ("helper.py", "session_cwd.py", "session_guard.py"):
        shutil.copy2(os.path.join(HELPER_DIR, name), os.path.join(DIST, "helper"))
    shutil.copy2(os.path.join(REPO, "guard", "block_critical_repos.py"), os.path.join(DIST, "helper"))
    shutil.copy2(os.path.join(out, "critical-repos.json"), os.path.join(DIST, "helper"))
    shutil.copy2(os.path.join(out, "repo-settings.json"), os.path.join(DIST, "policy"))
    shutil.rmtree(out)
    shutil.copytree(PYTHON, os.path.join(DIST, "python"))
    subprocess.run([CSC, "/nologo", "/optimize", "/target:exe", "/out:" + os.path.join(DIST, "crg-policy-helper.exe"),
                    os.path.join(HELPER_DIR, "crg-policy-helper.cs")], check=True)
    with open(os.path.join(DIST, "launcher.cfg"), "w", encoding="ascii") as f:
        f.write("python\\python.exe\nhelper\\helper.py\n")
    # Self-check with the package's own Python and code, as the installed helper runs.
    check = subprocess.run([os.path.join(DIST, "python", "python.exe"), "-I", "-c",
                            "import sys; sys.path.insert(0, sys.argv[1]); import helper; p = helper.load_policy(); "
                            "[helper.build_settings(p, n, None, None) for n in p['profiles']]; "
                            "print('package self-check OK:', ', '.join(p['profiles']))",
                            os.path.join(DIST, "helper")], capture_output=True, text=True)
    shutil.rmtree(os.path.join(DIST, "helper", "__pycache__"), ignore_errors=True)
    if check.returncode:
        sys.exit("package self-check failed: " + (check.stderr or check.stdout))
    print(check.stdout.strip())
    print(f"\nBuilt {DIST}")


if __name__ == "__main__":
    main()
