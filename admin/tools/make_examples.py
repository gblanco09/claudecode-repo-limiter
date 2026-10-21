"""Regenerate developer/: an example of what the MDM leaves on an endpoint, from admin/policy/.

    python -I admin/tools/make_examples.py

Writes, with the Windows install paths:
  developer/managed-settings.json                  the only managed setting: policyHelper
  developer/repo-settings/launcher.cfg             what crg-policy-helper.exe runs
  developer/repo-settings/helper/critical-repos.json  \\ the files CI publishes
  developer/repo-settings/policy/repo-settings.json   / (build.py --out; clones the listed repos)
  developer/session-examples/settings-<tier>.json  what the helper returns to a session per tier

Run it again after changing admin/policy/. The files are generated: edit the policy, never them.
CRG_POLICY_DIR points it at another policy folder.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build  # noqa: E402
import helper  # noqa: E402

OUT = os.path.join(build.LOGIC_DIR, "developer")
# Windows install layout (developer/README.md).
HOME = r"C:\Program Files\ClaudeCode\repo-settings"
PATHS = {"${CRG_PYTHON}": HOME + r"\python\python.exe",
         "${CRG_GUARD}": HOME + r"\helper\block_critical_repos.py",
         "${CRG_HOME}": HOME}
# What the MDM writes to HKLM\SOFTWARE\Policies\ClaudeCode\Settings (refresh every 15 minutes).
POLICY_HELPER = {"policyHelper": {"path": HOME + r"\crg-policy-helper.exe",
                                  "timeoutMs": 15000, "refreshIntervalMs": 900000}}
# Example session folders, one per tier (the env block records them).
SESSIONS = [("critical", r"C:\Users\dev\repos\payments"),
            ("high", r"C:\Users\dev\repos\billing"),
            ("medium", r"C:\Users\dev\repos\docs"),
            ("unclassified", None)]
UNCLASSIFIED_FOLDER = r"C:\Users\dev\repos\other-project"


def substitute(obj):
    """The installed helper's own path substitution, with the Windows layout's values."""
    if isinstance(obj, str):
        for k, v in PATHS.items():
            obj = obj.replace(k, v)
        return obj
    if isinstance(obj, list):
        return [substitute(v) for v in obj]
    if isinstance(obj, dict):
        return {k: substitute(v) for k, v in obj.items()}
    return obj


def write(rel, data):
    path = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        if isinstance(data, str):
            f.write(data)
        else:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
    print("wrote", os.path.join("developer", rel))


def main():
    source = build.load_source()
    errors, _, _ = build.validate(source, build.load_reference())
    if errors:
        sys.exit("Policy not valid, run admin/tools/build.py --check:\n  " + "\n  ".join(errors))

    write("managed-settings.json", POLICY_HELPER)
    write(os.path.join("repo-settings", "launcher.cfg"), "python\\python.exe\nhelper\\helper.py\n")
    # The real, hashed policy files, exactly as CI builds them.
    tmp = os.path.join(OUT, "repo-settings", "policy-out")
    subprocess.run([sys.executable, "-I", os.path.join(HERE, "build.py"), "--out", tmp], check=True)
    for name, sub in (("critical-repos.json", "helper"), ("repo-settings.json", "policy")):
        os.makedirs(os.path.join(OUT, "repo-settings", sub), exist_ok=True)
        os.replace(os.path.join(tmp, name), os.path.join(OUT, "repo-settings", sub, name))
        print("wrote", os.path.join("developer", "repo-settings", sub, name))
    os.rmdir(tmp)

    runtime = build.build_runtime(source, plain=True, clone=False)
    for tier, folder in SESSIONS:
        if folder:
            profile = runtime["tier_profiles"].get(tier, runtime["default_profile"])
            repo = cwd = folder
        else:
            profile, repo, cwd = runtime["default_profile"], None, UNCLASSIFIED_FOLDER
        settings = helper.build_settings(runtime, profile, repo, cwd, substitute_paths=False)
        write(os.path.join("session-examples", f"settings-{tier}.json"), substitute(settings))


if __name__ == "__main__":
    main()
