"""session_guard.py with simulated hook events, no Claude Code needed.

    python -I tests/test_session_guard.py

Builds the e2e fixtures (tests/e2e/setup_fixtures.py) and their policy in a temp folder,
lays out a minimal install there (helper/ + policy/, as in Program Files) and feeds the
installed session_guard.py one hook event per case.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
BUILD = os.path.join(REPO, "admin", "tools", "build.py")
HELPER_DIR = os.path.join(REPO, "helper")
GUARD_HOOK = os.path.join(REPO, "guard", "block_critical_repos.py")
sys.path.insert(0, os.path.join(HERE, "e2e"))
import setup_fixtures  # noqa: E402


def install(tmp, fx):
    """Minimal CRG_HOME: helper code + guard + both policy files (plain, for readable failures)."""
    home = os.path.join(tmp, "home")
    out = os.path.join(tmp, "policy-out")
    subprocess.run([sys.executable, "-I", BUILD, "--out", out, "--plain"],
                   check=True, capture_output=True, env=dict(os.environ, CRG_POLICY_DIR=fx["policy"]))
    os.makedirs(os.path.join(home, "helper"))
    os.makedirs(os.path.join(home, "policy"))
    for f in ("helper.py", "session_cwd.py", "session_guard.py"):
        shutil.copy2(os.path.join(HELPER_DIR, f), os.path.join(home, "helper"))
    shutil.copy2(GUARD_HOOK, os.path.join(home, "helper"))
    shutil.copy2(os.path.join(out, "critical-repos.json"), os.path.join(home, "helper"))
    shutil.copy2(os.path.join(out, "repo-settings.json"), os.path.join(home, "policy"))
    return os.path.join(home, "helper", "session_guard.py")


def main():
    tmp = tempfile.mkdtemp(prefix="repo-settings-test-")
    try:
        fx = setup_fixtures.setup(os.path.join(tmp, "fx"))
        guard = install(tmp, fx)
        R = fx["repos"]
        low, med, high = (os.path.join(R, n) for n in ("sg-low", "sg-medium", "sg-high"))
        nested = fx["nested"]
        profiles = {"low": (low, "0", ""), "medium": (med, "0", ""), "high": (high, "1", "plan,default")}

        def call(profile, tool, tool_input, cwd=None, mode="default", event="PreToolUse", repo=None):
            env = {k: v for k, v in os.environ.items() if not k.startswith("CRG_")}
            if profile:
                r, confine, modes = profiles[profile]
                # repo="" simulates a session whose folder the helper couldn't determine.
                env.update(CRG_SESSION_PROFILE=profile, CRG_SESSION_REPO=r if repo is None else repo,
                           CRG_CONFINE_TO_REPO=confine, CRG_ALLOWED_MODES=modes)
            ev = {"hook_event_name": event, "cwd": cwd or repo or (profiles[profile][0] if profile else tmp),
                  "permission_mode": mode, "tool_name": tool, "tool_input": tool_input, "prompt": "hi"}
            p = subprocess.run([sys.executable, "-I", guard], input=json.dumps(ev).encode(), capture_output=True, env=env)
            if p.returncode != 0:
                return "ERROR " + p.stderr.decode()[-300:]
            if not p.stdout.strip():
                return "allow"
            d = json.loads(p.stdout)
            return "deny: " + (d.get("reason") or d["hookSpecificOutput"]["permissionDecisionReason"])

        cases = [
            ("low reads own repo",             "allow", ("low", "Read", {"file_path": os.path.join(low, "data.txt")})),
            ("low reads high repo",            "deny",  ("low", "Read", {"file_path": os.path.join(high, "data.txt")})),
            ("low reads medium repo",          "deny",  ("low", "Read", {"file_path": os.path.join(med, "data.txt")})),
            ("low greps parent of high",       "deny",  ("low", "Grep", {"pattern": "secret", "path": R})),
            ("low session cd'ed into high",    "deny",  ("low", "Bash", {"command": "ls"}, high)),
            ("high reads own subfolder",       "allow", ("high", "Read", {"file_path": os.path.join(high, "src", "deep", "f.txt")})),
            ("high reads low repo",            "deny",  ("high", "Read", {"file_path": os.path.join(low, "data.txt")})),
            ("high reads non-repo file",       "deny",  ("high", "Read", {"file_path": os.path.join(fx["dir"], "mcp-all.json")})),
            ("medium reads low repo",          "allow", ("medium", "Read", {"file_path": os.path.join(low, "data.txt")})),
            ("no profile (helper didn't run)", "deny",  (None, "Read", {})),
            ("high prompt in plan",            "allow", ("high", None, {}, None, "plan", "UserPromptSubmit")),
            ("high prompt in acceptEdits",     "deny",  ("high", None, {}, None, "acceptEdits", "UserPromptSubmit")),
            ("high tool in acceptEdits",       "deny",  ("high", "Read", {"file_path": os.path.join(high, "data.txt")}, None, "acceptEdits")),
            ("low prompt in acceptEdits",      "allow", ("low", None, {}, None, "acceptEdits", "UserPromptSubmit")),
            ("low greps own root w/ nested high", "deny",  ("low", "Grep", {"pattern": "x", "path": nested}, nested, "default", "PreToolUse", nested)),
            ("low greps with no path (cwd)",      "deny",  ("low", "Grep", {"pattern": "x"}, nested, "default", "PreToolUse", nested)),
            ("low grep -r . (shell)",             "deny",  ("low", "Bash", {"command": "grep -r secret ."}, nested, "default", "PreToolUse", nested)),
            ("low reads own file w/ nested high", "allow", ("low", "Read", {"file_path": os.path.join(nested, "data.txt")}, nested, "default", "PreToolUse", nested)),
            # Session folder unknown (CRG_SESSION_REPO empty): confined to the repo of its cwd.
            ("high, folder unknown, reads own repo",  "allow", ("high", "Read", {"file_path": os.path.join(high, "data.txt")}, high, "default", "PreToolUse", "")),
            ("high, folder unknown, writes low repo", "deny",  ("high", "Write", {"file_path": os.path.join(low, "leak.txt")}, high, "default", "PreToolUse", "")),
            ("high, folder unknown, outside repos",   "deny",  ("high", "Read", {"file_path": os.path.join(fx["dir"], "mcp-all.json")}, fx["dir"], "default", "PreToolUse", "")),
        ]
        if os.name == "nt":  # Git Bash drive paths (/c/...) must resolve like C:\...
            cases.append(("low cats high (git-bash path)", "deny",
                          ("low", "Bash", {"command": "cat /" + high[0].lower() + high[2:].replace("\\", "/") + "/data.txt"})))
        bad = 0
        for name, want, args in cases:
            got = call(*args)
            ok = got.startswith(want)
            bad += not ok
            print(f"{'OK  ' if ok else 'FAIL'} {name:36} -> {got[:130]}")
        print(f"\n{len(cases) - bad}/{len(cases)} OK")
        return 1 if bad else 0
    finally:
        shutil.rmtree(tmp, onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))


if __name__ == "__main__":
    sys.exit(main())
