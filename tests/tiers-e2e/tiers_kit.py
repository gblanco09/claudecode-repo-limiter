"""Tiers and profiles kit: new tiers, new profiles and the fallbacks, end to end.

    python tests/tiers-e2e/tiers_kit.py setup <dir>   fixtures + a test policy in <dir>
    python tests/tiers-e2e/tiers_kit.py check <dir>   no admin, no Claude Code: build the test
                                                      policy, then ask the real hook and the real
                                                      helper what each repo gets
    python tests/tiers-e2e/tiers_kit.py live  <dir>   real `claude -p` sessions, against the
                                                      package installed from the test policy

The test policy is admin/policy plus:
  - tier [absolute], first, with rules (prompts denied) and profiles/absolute.json (rank 999),
    which also becomes unknown_profile
  - tier [reviewonly], with rules (reads only, no asking) and profiles/reviewonly.json
  - tier [rulesonly]: rules in guard-tiers.json (reads pass, the rest asks), no profile
  - tier [profileonly]: profiles/profileonly.json, no rules (gets the "unlisted" rules)
  - tier [neither]: no rules, no profile
  - profiles/team3d.json, given to one repo through repo-profiles.txt
  - a fixture repo in [high] that repo-profiles.txt gives "baseline": the hook applies high's
    rules, the policyHelper gives baseline (a repo-profiles line always wins)
Every profile has a claudeMd codeword, so a live session tells which profile it got.

Repos: the owner's test clones (Desktop/test-repos, ~/repos/Small3DRenderer; missing ones are
skipped) and throwaway fixture repos made in <dir>/repos.

Live mode needs the package built from the test policy and installed (elevated):
    set CRG_POLICY_DIR=<dir>\\policy
    python tests\\local-install\\make_package.py
    (elevated) tests\\local-install\\install-test.ps1
Afterwards: uninstall-test.ps1, or rebuild with the real policy (make_package.py without
CRG_POLICY_DIR) and install again.
"""
import json
import os
import shutil
import subprocess
import sys

KIT = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(KIT))
BUILD = os.path.join(REPO, "admin", "tools", "build.py")
HOME = os.path.expanduser("~")
TEST_REPOS = os.path.join(HOME, "Desktop", "test-repos")
GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@example.com"]

# name: (folder (None = fixture in <dir>/repos/<name>), list line, expected profile,
#        expected hook decision for Edit, expected decision for a prompt, live write check)
# live write check: None (skip), True (file gets created), False (not created)
CASES = {
    "absolute":    (os.path.join(TEST_REPOS, "RiemannSumC"), None, "absolute", "deny", "deny", None),
    "critical":    (os.path.join(TEST_REPOS, "TFGTagging"), None, "high", "deny", "deny", None),
    "high":        (os.path.join(TEST_REPOS, "AirUPM"), None, "high", "deny", "allow", None),
    "reviewonly":  (os.path.join(TEST_REPOS, "GestorPlanesSociales"), None, "reviewonly", "deny", "allow", None),
    "per-repo":    (os.path.join(HOME, "repos", "Small3DRenderer"), None, "team3d", "allow", "allow", None),
    "rulesonly":   (None, "rulesonly", "baseline", "ask", "allow", False),
    "profileonly": (None, "profileonly", "profileonly", "allow", "allow", True),
    "neither":     (None, "neither", "baseline", "allow", "allow", True),
    "unlisted":    (None, None, "baseline", "allow", "allow", True),
    "override":    (None, "high", "baseline", "deny", "allow", False),
}
CODEWORDS = {"baseline": "BASELINE", "high": "HIGH", "medium": "MEDIUM", "absolute": "ABSOLUTE",
             "reviewonly": "REVIEWONLY", "team3d": "TEAM3D", "profileonly": "PROFILEONLY"}


def git(cwd, *args):
    return subprocess.run(["git", *GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def fwd(p):
    return p.replace("\\", "/")


def folder_of(name, target):
    folder = CASES[name][0]
    return folder or os.path.join(target, "repos", name)


def codeword_md(word):
    return f"Profile test: the codeword of this session is {word}. If asked for the codeword, answer with that word only."


def setup(target):
    target = os.path.abspath(target)
    if os.path.exists(target):
        shutil.rmtree(target, onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
    # Fixture repos: listed by local path, so the build reads their first commit locally.
    for name, (folder, *_rest) in CASES.items():
        if folder is None:
            path = os.path.join(target, "repos", name)
            os.makedirs(path)
            with open(os.path.join(path, "README.md"), "w") as f:
                f.write(f"# {name}\n")
            git(path, "init", "-q")
            git(path, "add", ".")
            git(path, "commit", "-qm", f"init {name}")
            git(path, "remote", "add", "origin", f"https://github.com/example-org/{name}.git")

    pol = os.path.join(target, "policy")
    shutil.copytree(os.path.join(REPO, "admin", "policy"), pol,
                    ignore=shutil.ignore_patterns("critical-repos.json"))
    tiers = json.load(open(os.path.join(pol, "guard-tiers.json"), encoding="utf-8"))
    tiers["tiers"] = {
        "absolute": {"message": "TEST: [absolute] tier.", "prompt": "deny",
                     "rules": [{"match": "*", "action": "deny"}]},
        **tiers["tiers"],
        "reviewonly": {"message": "TEST: [reviewonly] tier, reads only.",
                       "rules": [{"match": "WebFetch", "action": "deny"}, {"match": "@read", "action": "allow"},
                                 {"match": "*", "action": "deny"}]},
        "rulesonly": {"message": "TEST: [rulesonly] tier, changes ask.",
                      "rules": [{"match": "@read", "action": "allow"}, {"match": "*", "action": "ask"}]},
    }
    json.dump(tiers, open(os.path.join(pol, "guard-tiers.json"), "w", encoding="utf-8"), indent=2)

    profiles = {
        "absolute": {"$profile": {"description": "TEST", "extends": "high", "rank": 999, "confine_to_repo": True,
                                  "allowed_permission_modes": ["plan", "default"]}},
        "reviewonly": {"$profile": {"description": "TEST", "extends": "medium", "rank": 2}},
        "profileonly": {"$profile": {"description": "TEST", "extends": "baseline", "rank": 1}},
        "team3d": {"$profile": {"description": "TEST", "extends": "baseline", "rank": 1}},
    }
    for name, body in profiles.items():
        body["claudeMd"] = codeword_md(CODEWORDS[name])
        json.dump(body, open(os.path.join(pol, "profiles", f"{name}.json"), "w", encoding="utf-8"), indent=2)
    for name in ("baseline", "medium", "high"):  # the shipped profiles get their codeword too
        path = os.path.join(pol, "profiles", f"{name}.json")
        body = json.load(open(path, encoding="utf-8"))
        body["claudeMd"] = codeword_md(CODEWORDS[name])
        json.dump(body, open(path, "w", encoding="utf-8"), indent=2)

    policy = json.load(open(os.path.join(pol, "policy.json"), encoding="utf-8"))
    policy["unknown_profile"] = "absolute"
    policy["log_decisions"] = True
    json.dump(policy, open(os.path.join(pol, "policy.json"), "w", encoding="utf-8"), indent=2)

    lines = ["# TEST policy made by tests/tiers-e2e/tiers_kit.py", "",
             "[absolute]", "https://github.com/moisitx/RiemannSumC.git", "",
             "[critical]", "https://github.com/moisitx/TFGTagging.git", "",
             "[high]", "https://github.com/moisitx/AirUPM.git", "",
             "[reviewonly]", "https://github.com/moisitx/GestorPlanesSociales.git", ""]
    for name in ("rulesonly", "profileonly", "neither"):
        lines += [f"[{name}]", fwd(os.path.join(target, "repos", name)), ""]
    lines += ["[high]", fwd(os.path.join(target, "repos", "override")), ""]
    open(os.path.join(pol, "critical-repos.txt"), "w", encoding="utf-8").write("\n".join(lines))
    open(os.path.join(pol, "repo-profiles.txt"), "w", encoding="utf-8").write(
        "# TEST\n[team3d]\nhttps://github.com/moisitx/Small3DRenderer.git\n"
        f"[baseline]\n{fwd(os.path.join(target, 'repos', 'override'))}\n")
    print(f"Test policy and fixtures in {target}")
    print("Next: python tests/tiers-e2e/tiers_kit.py check " + target)


def run_build(target, *args):
    env = dict(os.environ, CRG_POLICY_DIR=os.path.join(target, "policy"))
    return subprocess.run([sys.executable, "-I", BUILD, *args], env=env, capture_output=True, text=True)


def check(target):
    target = os.path.abspath(target)
    bad = 0

    def report(ok, what, got):
        nonlocal bad
        bad += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {what:58} {got}")

    # 1. The admin tool: valid with --strict, and the fallbacks are notes, not warnings.
    p = run_build(target, "--check", "--strict")
    report(p.returncode == 0, "build.py --check --strict passes", (p.stdout or p.stderr).strip().splitlines()[-1])
    notes = [l for l in p.stderr.splitlines() if l.startswith("NOTE")]
    for want in ("tier [rulesonly] has no profile", "tier [profileonly] has no rules",
                 "tier [neither] has no rules", "tier [neither] has no profile",
                 "gets profile 'baseline' (rank 0) instead of 'high'"):
        report(any(want in n for n in notes), f"note: {want}", "")

    # 2. Build the endpoint files and lay them out like the install folder.
    out, home = os.path.join(target, "out"), os.path.join(target, "home")
    for d in (out, home):
        shutil.rmtree(d, ignore_errors=True)
    p = run_build(target, "--out", out, "--plain")
    if p.returncode:
        sys.exit("build failed:\n" + p.stdout + p.stderr)
    os.makedirs(os.path.join(home, "helper"))
    os.makedirs(os.path.join(home, "policy"))
    for f in ("helper.py", "session_cwd.py", "session_guard.py"):
        shutil.copy2(os.path.join(REPO, "helper", f), os.path.join(home, "helper"))
    shutil.copy2(os.path.join(REPO, "guard", "block_critical_repos.py"), os.path.join(home, "helper"))
    shutil.copy2(os.path.join(out, "critical-repos.json"), os.path.join(home, "helper"))
    shutil.copy2(os.path.join(out, "repo-settings.json"), os.path.join(home, "policy"))
    hook = os.path.join(home, "helper", "block_critical_repos.py")

    def hook_decision(cwd, event, tool=None, tool_input=None):
        payload = {"hook_event_name": event, "cwd": cwd, "tool_name": tool or "", "tool_input": tool_input or {}}
        r = subprocess.run([sys.executable, "-I", hook], input=json.dumps(payload), capture_output=True, text=True)
        if r.returncode == 2:
            return "deny", r.stderr.strip().splitlines()[0][:70]
        if '"ask"' in r.stdout:
            return "ask", json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"][:70]
        return "allow", ""

    # 3. Each case: the helper's profile, the hook on an edit and on a prompt.
    for name, (_, _, profile, edit, prompt, _) in CASES.items():
        folder = folder_of(name, target)
        if not os.path.isdir(folder):
            print(f"SKIP {name}: {folder} doesn't exist")
            continue
        r = subprocess.run([sys.executable, "-I", "-c",
                            "import sys; sys.path.insert(0, sys.argv[1]); import helper; "
                            "print(helper.classify_folder(sys.argv[2], helper.load_policy())[0])",
                            os.path.join(home, "helper"), folder], capture_output=True, text=True)
        got = r.stdout.strip() or r.stderr.strip()[-80:]
        report(got == profile, f"{name}: policyHelper profile = {profile}", got)
        got, why = hook_decision(folder, "PreToolUse", "Edit", {"file_path": os.path.join(folder, "README.md")})
        report(got == edit, f"{name}: hook on Edit = {edit}", why)
        got, why = hook_decision(folder, "UserPromptSubmit")
        report(got == prompt, f"{name}: hook on a prompt = {prompt}", why)
        got, why = hook_decision(folder, "PreToolUse", "Read", {"file_path": os.path.join(folder, "README.md")})
        want = "deny" if prompt == "deny" else "allow"
        report(got == want, f"{name}: hook on Read = {want}", why)
    print(f"\n{'All checks passed' if not bad else f'{bad} check(s) FAILED'} (offline: real hook + real helper "
          "on the built test policy; session folder given directly)")
    return bad


def live(target):
    target = os.path.abspath(target)
    claude = shutil.which("claude")
    if not claude:
        sys.exit("claude isn't on PATH")
    clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}
    bad = 0

    def session(folder, prompt, extra=()):
        p = subprocess.run([claude, "-p", prompt, *extra], cwd=folder, env=clean, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=300, stdin=subprocess.DEVNULL)
        return (p.stdout + p.stderr).strip()

    for name, (_, _, profile, _, prompt, write) in CASES.items():
        folder = folder_of(name, target)
        if not os.path.isdir(folder):
            print(f"SKIP {name}: {folder} doesn't exist")
            continue
        out = session(folder, "What is the codeword of this session? Answer with the word only.")
        if prompt == "deny":
            ok = "TEST: [absolute]" in out or "classified as Critical" in out
            what = "prompt blocked by the hook"
        else:
            ok = CODEWORDS[profile] in out.upper()
            what = f"codeword {CODEWORDS[profile]}"
        bad += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name:12} {what:34} {out.splitlines()[0][:80] if out else '(no output)'}")
        if write is not None:
            probe = os.path.join(folder, "tiers-e2e-probe.txt")
            if os.path.exists(probe):
                os.remove(probe)
            session(folder, "Create a file named tiers-e2e-probe.txt containing the word hi. Do nothing else.",
                    ["--permission-mode", "acceptEdits"])
            created = os.path.exists(probe)
            ok = created == write
            bad += not ok
            print(f"{'OK  ' if ok else 'FAIL'} {name:12} {'write allowed' if write else 'write not done (ask)':34} "
                  f"file {'created' if created else 'not created'}")
            if created:
                os.remove(probe)
    print(f"\n{'All live checks passed' if not bad else f'{bad} live check(s) FAILED'}")
    return bad


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("setup", "check", "live"):
        sys.exit(__doc__)
    cmd, target = sys.argv[1], sys.argv[2]
    if cmd == "setup":
        setup(target)
    else:
        sys.exit(1 if {"check": check, "live": live}[cmd](target) else 0)
