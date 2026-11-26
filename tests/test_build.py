"""The admin tool must catch the usual mistakes before anything ships.

    python -I tests/test_build.py
Each case copies admin/policy/ to a temp folder, breaks one thing and runs build.py --check on it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(REPO, "admin", "tools", "build.py")
POLICY = os.path.join(REPO, "admin", "policy")


def edit_profile(name, fn):
    def apply(d):
        path = os.path.join(d, "profiles", name + ".json")
        data = json.load(open(path, encoding="utf-8"))
        fn(data)
        json.dump(data, open(path, "w", encoding="utf-8"))
    return apply


def write(rel, text):
    def apply(d):
        with open(os.path.join(d, rel), "w", encoding="utf-8") as f:
            f.write(text)
    return apply


def append(rel, text):
    def apply(d):
        with open(os.path.join(d, rel), "a", encoding="utf-8") as f:
            f.write(text)
    return apply


def edit_tiers(fn):
    def apply(d):
        path = os.path.join(d, "guard-tiers.json")
        data = json.load(open(path, encoding="utf-8"))
        fn(data)
        json.dump(data, open(path, "w", encoding="utf-8"))
    return apply


def add_tier(name, definition, repo):
    """A new tier (first in order) and one repo listed under it."""
    def apply(d):
        edit_tiers(lambda t: t.update(tiers={name: definition, **t["tiers"]}))(d)
        append("critical-repos.txt", f"\n[{name}]\n{repo}\n")(d)
    return apply


# (name, mutation, expected exit code, text that must appear in the output)
CASES = [
    ("unchanged policy is valid", lambda d: None, 0, "Policy valid"),
    ("unchanged policy passes --strict", lambda d: None, 0, "0 warning(s)"),
    ("repo listed before a header", append("repo-profiles.txt", "https://github.com/a/b.git\n"), 1,
     "before any [profile] header"),
    ("typo at top level", edit_profile("high", lambda p: p.update(modle="x")), 0, "Did you mean 'model'"),
    ("typo nested", edit_profile("medium", lambda p: p["permissions"].update(defualtMode="plan")), 0,
     "Did you mean 'permissions.defaultMode'"),
    ("typo fails with --strict", edit_profile("high", lambda p: p.update(modle="x")), 1, "--strict"),
    ("global-config key can't apply", edit_profile("medium", lambda p: p.update(diffTool="auto")), 0,
     "'diffTool' lives in ~/.claude.json"),
    ("delivery-control key can't apply", edit_profile("medium", lambda p: p.update(policyHelper={"path": "x"})), 0,
     "'policyHelper' configures how managed settings are delivered"),
    ("'key+' and free-form env/hooks are fine",
     edit_profile("medium", lambda p: p.update({"env": {"ANY_VAR": "1"}, "permissions": {"deny+": ["Bash(curl *)"]}})), 0,
     "0 warning(s)"),
    ("extends a missing profile", edit_profile("medium", lambda p: p["$profile"].update(extends="nope")), 1,
     "unknown profile 'nope'"),
    ("extends cycle", edit_profile("baseline", lambda p: p["$profile"].update(extends="medium")), 1, "profile cycle"),
    ("unknown $profile key", edit_profile("medium", lambda p: p["$profile"].update(rnak=2)), 1, "unknown $profile keys"),
    ("bad permission mode", edit_profile("high", lambda p: p["$profile"].update(allowed_permission_modes=["readonly"])), 1,
     "unknown mode 'readonly'"),
    ("invalid JSON", write("profiles/medium.json", "{ nope"), 1, "invalid JSON"),
    ("repo under a missing profile", append("repo-profiles.txt", "\n[ghost]\nhttps://github.com/a/b.git\n"), 1,
     "[ghost] is not a file in profiles/"),
    ("bad token on a repo line", append("repo-profiles.txt", "\n[medium]\nhttps://github.com/a/b.git sha=123\n"), 1,
     "unexpected 'sha=123'"),
    ("tier mapped to missing profile", write("policy.json", json.dumps({"default_profile": "baseline", "unknown_profile": "high",
                                                                          "tier_profiles": {"high": "top"}})), 1,
     "maps 'high' to missing profile 'top'"),
    ("custom tier used in the list",
     add_tier("absolute", {"prompt": "deny", "rules": [{"match": "*", "action": "deny"}]}, "https://github.com/a/b.git"), 0,
     "Policy valid"),
    ("tier without rules or profile: notes, still valid with --strict",
     append("critical-repos.txt", "\n[gold]\nhttps://github.com/a/b.git\n"), 0, "0 warning(s), 2 note(s)"),
    ("tier without rules gets a note", append("critical-repos.txt", "\n[gold]\nhttps://github.com/a/b.git\n"), 0,
     "tier [gold] has no rules in guard-tiers.json"),
    ("tier without profile gets a note", append("critical-repos.txt", "\n[gold]\nhttps://github.com/a/b.git\n"), 0,
     "the policyHelper gives its repos 'baseline'"),
    ("tier name that looks like a typo fails --strict",
     append("critical-repos.txt", "\n[hihg]\nhttps://github.com/a/b.git\n"), 1, "looks like 'high'"),
    ("tier with rules but no profile gets a note",
     add_tier("absolute", {"rules": [{"match": "*", "action": "deny"}]}, "https://github.com/a/b.git"), 0,
     "tier [absolute] has no profile"),
    ("rule with a bad action",
     edit_tiers(lambda t: t["tiers"]["high"]["rules"].__setitem__(0, {"match": "@read", "action": "maybe"})), 1,
     "action must be one of allow, ask, deny"),
    ("rule with an unknown tool set",
     edit_tiers(lambda t: t["tiers"]["medium"]["rules"].insert(0, {"match": "@nope", "action": "deny"})), 1,
     "unknown tool set @nope"),
    ("prompt can't ask", edit_tiers(lambda t: t["tiers"]["high"].update(prompt="ask")), 1,
     "prompt must be one of allow, deny"),
    ("unknown key in a tier", edit_tiers(lambda t: t["tiers"]["high"].update(rulez=[])), 1, 'unknown key "rulez"'),
    ("last rule isn't *", edit_tiers(lambda t: t["tiers"]["high"]["rules"].pop()), 0, "the last rule isn't \"*\""),
    ("write tool in an allowed set", edit_tiers(lambda t: t["tool_sets"]["read"]["tools"].append("Edit")), 0,
     "tool set 'read' is used to allow calls but contains Edit"),
    ("write command in an allowed set fails --strict",
     edit_tiers(lambda t: t["tool_sets"]["read"]["commands"].append("rm")), 1, "contains rm"),
    ("\"writes\": true silences it",
     edit_tiers(lambda t: (t["tool_sets"]["read"]["commands"].append("rm"), t["tool_sets"]["read"].update(writes=True))), 0,
     "0 warning(s)"),
    ("lower-rank repo profile: a note, passes --strict",
     append("repo-profiles.txt", "\n[baseline]\nhttps://github.com/moisitx/AirUPM.git\n"), 0,
     "gets profile 'baseline' (rank 0) instead of 'high' (rank 3)"),
    ("tier list starting without a header", write("critical-repos.txt", "https://github.com/a/b.git\n[high]\n"), 1,
     "before any [tier] header"),
    ("default_profile missing", write("policy.json", json.dumps({"default_profile": "base", "unknown_profile": "high"})), 1,
     "default_profile 'base' is not a file"),
]

bad = 0
for name, mutate, want_code, want_text in CASES:
    with tempfile.TemporaryDirectory() as tmp:
        d = os.path.join(tmp, "policy")
        shutil.copytree(POLICY, d,
                        ignore=shutil.ignore_patterns("__pycache__"))
        mutate(d)
        args = [sys.executable, "-I", BUILD, "--check"] + (["--strict"] if "--strict" in name else [])
        p = subprocess.run(args, capture_output=True, text=True, env=dict(os.environ, CRG_POLICY_DIR=d))
        out = p.stdout + p.stderr
        ok = p.returncode == want_code and want_text in out
        bad += not ok
        line = next((l for l in out.splitlines() if want_text in l), out.strip().splitlines()[-1] if out.strip() else "")
        print(f"{'OK  ' if ok else 'FAIL'} {name:40} exit={p.returncode} {line.strip()[:130]}")
print(f"\n{len(CASES) - bad}/{len(CASES)} OK")
sys.exit(1 if bad else 0)
