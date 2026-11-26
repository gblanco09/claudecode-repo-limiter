#!/usr/bin/env python3
"""
Build critical-repos.json from a plain list of repository URLs and the tier rules.

Usage:  python admin/tools/build_policy.py [critical-repos.txt] [critical-repos.json] [--plain]
        (defaults: both files in admin/policy/)

guard-tiers.json, next to critical-repos.txt, defines the tiers: their names (in
order: when a repo is listed in two tiers, the first one wins), what each allows
(prompts, and rules over tools and tool sets) and the tool sets. Without it, the
guard's built-in tiers are used (high, medium, low).

critical-repos.txt has one clone URL per line under a [tier] header (blank lines and
# comments ok). A tier that guard-tiers.json doesn't define gets the "unlisted" rules
(after the defined tiers in order), with a note, or a warning when its name looks
like a defined tier (a typo would otherwise drop the repos' protection). A
"message: ..." line under a header still overrides that tier's message, but the
message belongs in guard-tiers.json.
For each repo this does a history-only clone (no file contents) into
a temp dir, reads its root commit SHA(s), and writes the URL and the SHAs to the
policy under its tier.

The output stores only salted scrypt hashes of those identities (fresh salt on
every build), so the deployed file doesn't reveal the repo list. Keep
critical-repos.txt on the admin side only. --plain writes readable values
instead, for debugging.

If the git host redirects a URL (repo renamed or transferred), both the listed
and the new URL go into the policy and a warning tells you to update the list.
Existing "fail_closed" and per-tier "message" values in the output file are
preserved when nothing else sets them.
"""

import datetime
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

_here = os.path.dirname(os.path.abspath(__file__))
# The guard's code: guard/ in this repo, or in CRG_LOGIC_DIR (a checkout of it) in the admin repo.
LOGIC_DIR = os.environ.get("CRG_LOGIC_DIR") or os.path.dirname(os.path.dirname(_here))
sys.path[:0] = [_here, os.path.join(LOGIC_DIR, "guard")]
POLICY_DIR = os.path.join(os.path.dirname(_here), "policy")
import block_critical_repos as guard  # noqa: E402
from block_critical_repos import hash_identity, normalize_remote  # noqa: E402

# ~35 ms per hash on a laptop; a repo has 2-3 identities per hook call.
SCRYPT_PARAMS = {"algorithm": "scrypt", "n": 2 ** 14, "r": 8, "p": 1}


def inspect_repo(url, workdir):
    """Return (root commit SHAs, URL the host redirected to or None)."""
    dest = os.path.join(workdir, hashlib.sha256(url.encode()).hexdigest()[:16])
    clone = subprocess.run(["git", "clone", "--bare", "--filter=blob:none", url, dest],
                           check=True, capture_output=True, text=True)
    m = re.search(r"redirecting to (\S+)", clone.stderr)
    redirect = m.group(1).rstrip("/") if m else None
    out = subprocess.run(["git", "-C", dest, "rev-list", "--max-parents=0", "--all"],
                         check=True, capture_output=True, text=True).stdout
    return out.split(), redirect


# Tool names and shell commands that change files or run arbitrary code. A tool
# set that contains one and is used in an "allow" rule gets a warning, unless the
# set says "writes": true (the admin meant it).
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash", "PowerShell"}
WRITE_COMMANDS = {
    "rm", "rmdir", "mv", "cp", "tee", "touch", "dd", "chmod", "chown", "chgrp", "ln", "mkdir",
    "truncate", "shred", "unlink", "install", "patch", "curl", "wget", "scp", "rsync",
    "bash", "sh", "zsh", "pwsh", "powershell", "cmd", "python", "python3", "node", "perl", "ruby",
    "set-content", "sc", "add-content", "ac", "out-file", "remove-item", "ri", "del", "erase", "rd",
    "move-item", "mi", "move", "copy-item", "cpi", "copy", "new-item", "ni", "rename-item", "rni",
    "ren", "set-item", "si", "clear-content", "clc", "invoke-expression", "iex", "invoke-webrequest",
    "iwr", "invoke-restmethod", "irm", "start-process", "saps", "start",
}
TOP_KEYS = {"description", "tool_sets", "unlisted", "tiers"}
TIER_KEYS = {"description", "message", "prompt", "rules"}


def load_guard_tiers(policy_dir):
    """The tier rules: policy_dir/guard-tiers.json, or the guard's built-in tiers."""
    path = os.path.join(policy_dir, "guard-tiers.json")
    if not os.path.exists(path):
        return guard.default_rules(), None
    with open(path, encoding="utf-8") as f:
        try:
            return json.load(f), path
        except ValueError as e:
            sys.exit(f"{path}: invalid JSON: {e}")


def add_listed_tiers(rules, listed):
    """Tiers used in critical-repos.txt but not defined: give them the "unlisted" rules.

    Returns (rules with those tiers appended, warnings, notes). A name close to a
    defined tier is a warning (probably a typo), any other one a note.
    """
    defined = list(rules["tiers"])
    unlisted = rules.get("unlisted") or {"rules": [{"match": "*", "action": "allow"}]}
    tiers, warnings, notes = dict(rules["tiers"]), [], []
    for name in listed:
        if name in tiers:
            continue
        tiers[name] = {"prompt": unlisted.get("prompt", "allow"), "rules": unlisted["rules"]}
        close = difflib.get_close_matches(name, defined, n=1, cutoff=0.75)
        if close:
            warnings.append(f"[{name}] in critical-repos.txt isn't a tier in guard-tiers.json but looks like "
                            f"'{close[0]}': its repos get the \"unlisted\" rules. Fix the name, or add "
                            f"'{name}' to guard-tiers.json if it is a new tier")
        else:
            notes.append(f"tier [{name}] has no rules in guard-tiers.json: the hook treats its repos like "
                         "repos in no tier (the \"unlisted\" rules)")
    return {**rules, "tiers": tiers}, warnings, notes


def validate_guard_tiers(rules):
    """(errors, warnings) for the tier rules of guard-tiers.json."""
    if not isinstance(rules, dict) or not isinstance(rules.get("tiers"), dict) or not rules["tiers"]:
        return ["needs a \"tiers\" object with at least one tier"], []
    tool_sets = rules.get("tool_sets") or {}
    unlisted = rules.get("unlisted") or {"rules": [{"match": "*", "action": "allow"}]}
    errors = guard.check_rules(rules["tiers"], tool_sets, unlisted)
    warnings = []
    for key in set(rules) - TOP_KEYS:
        errors.append(f"unknown key \"{key}\" (allowed: {', '.join(sorted(TOP_KEYS))})")
    for name in rules["tiers"]:
        if not re.fullmatch(r"\w+", name):
            errors.append(f"tier name '{name}': use only letters, digits and _")
    allowed_sets = set()
    for where, t in [("unlisted", unlisted)] + [(f"tier '{n}'", t) for n, t in rules["tiers"].items()]:
        if not isinstance(t, dict) or not isinstance(t.get("rules"), list):
            continue  # check_rules reported it
        for key in set(t) - TIER_KEYS:
            errors.append(f"{where}: unknown key \"{key}\" (allowed: {', '.join(sorted(TIER_KEYS))})")
        ok_rules = [r for r in t["rules"] if isinstance(r, dict)]
        if ok_rules and ok_rules[-1].get("match") != "*":
            warnings.append(f"{where}: the last rule isn't \"*\", so calls no rule matches are denied; "
                            "end with an explicit {\"match\": \"*\", \"action\": ...}")
        allowed_sets |= {r["match"][1:] for r in ok_rules
                         if r.get("action") == "allow" and str(r.get("match", "")).startswith("@")}
    for name in sorted(allowed_sets & set(tool_sets)):
        ts = tool_sets[name]
        if not isinstance(ts, dict) or ts.get("writes"):
            continue
        risky = sorted(WRITE_TOOLS & set(ts.get("tools", [])))
        risky += sorted({c for c in ts.get("commands", []) if c.lower() in WRITE_COMMANDS})
        if risky:
            warnings.append(f"tool set '{name}' is used to allow calls but contains {', '.join(risky)}, which "
                            "can change files or run any program; remove them, or add \"writes\": true "
                            "to the set if that is intended")
    return errors, warnings


def read_list(src, tier_names=None):
    """Return ({tier: [urls]}, {tier: message}) from the admin's list file.

    tier_names: the tiers to accept, or None to accept any [name] header (the
    result then also has the tiers in the order the file first uses them).
    """
    urls = {t: [] for t in tier_names or ()}
    messages = {}
    tier = None  # no tier until the first [tier] header
    with open(src, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.fullmatch(r"\[(\w+)\]", line)
            if not m and tier is None:
                sys.exit(f"{src}:{n}: '{line}' comes before any [tier] header")
            if line.lower().startswith("message:"):
                messages[tier] = line.split(":", 1)[1].strip()
                continue
            if m:
                tier = m.group(1).lower()
                if tier_names is not None and tier not in tier_names:
                    sys.exit(f"{src}:{n}: unknown tier [{m.group(1)}]; the tiers are: "
                             f"{', '.join(tier_names)}")
                urls.setdefault(tier, [])
                continue
            urls.setdefault(tier, []).append(line)
    return urls, messages


def main():
    args = [a for a in sys.argv[1:] if a != "--plain"]
    plain = "--plain" in sys.argv[1:]
    src = args[0] if args else os.path.join(POLICY_DIR, "critical-repos.txt")
    dst = args[1] if len(args) > 1 else os.path.join(POLICY_DIR, "critical-repos.json")
    rules, rules_path = load_guard_tiers(os.path.dirname(os.path.abspath(src)))
    errors, warnings = validate_guard_tiers(rules)
    if errors:
        sys.exit("\n".join(f"ERROR   {rules_path}: {e}" for e in errors))
    urls, messages = read_list(src)
    rules, more_warnings, notes = add_listed_tiers(rules, list(urls))
    tier_names = list(rules["tiers"])
    urls = {t: urls.get(t, []) for t in tier_names}
    for w in warnings + more_warnings:
        print(f"WARNING {rules_path or 'built-in tiers'}: {w}", file=sys.stderr)
    for n in notes:
        print(f"NOTE    {n}", file=sys.stderr)

    old = {}
    if os.path.exists(dst):
        with open(dst, encoding="utf-8") as f:
            old = json.load(f)
    policy = {k: old[k] for k in ("fail_closed",) if k in old}
    policy.setdefault("fail_closed", True)
    params = None if plain else {**SCRYPT_PARAMS, "salt": os.urandom(16).hex()}

    def encode(kind, value):
        return value if plain else hash_identity(kind, value, params)

    tiers, failed, seen_roots = {}, [], {}
    with tempfile.TemporaryDirectory() as tmp:
        for tier in tier_names:
            definition = rules["tiers"][tier]
            old_tier = (old.get("tiers") or {}).get(tier) or {}
            message = messages.get(tier) or definition.get("message") or old_tier.get("message")
            remotes, roots = [], []
            for url in urls[tier]:
                try:
                    shas, redirect = inspect_repo(url, tmp)
                except subprocess.CalledProcessError as e:
                    failed.append(url)
                    print(f"FAILED  [{tier}] {url}: {e.stderr.strip()}", file=sys.stderr)
                    continue
                for u in [url] + ([redirect] if redirect else []):
                    key = encode("remote", normalize_remote(u))
                    if key not in remotes:
                        remotes.append(key)
                if redirect and normalize_remote(redirect) != normalize_remote(url):
                    print(f"WARNING [{tier}] {url} redirects to {redirect}; both are in the "
                          "policy, but update the list to the new URL", file=sys.stderr)
                for s in shas:
                    if s in seen_roots and seen_roots[s] != tier:
                        # Forks share root commits; the guard applies the first matching tier.
                        print(f"WARNING root commit {s[:12]} of {url} is also in "
                              f"[{seen_roots[s]}]; the tier listed first in guard-tiers.json wins",
                              file=sys.stderr)
                    seen_roots.setdefault(s, tier)
                    key = encode("root", s)
                    if key not in roots:
                        roots.append(key)
                print(f"ok      [{tier}] {url}  ->  {len(shas)} root commit(s)")
            tiers[tier] = {**({"message": message} if message else {}),
                           "prompt": definition.get("prompt", "allow"), "rules": definition["rules"],
                           "remotes": remotes, "root_commits": roots}

    if params:
        policy["hash"] = params
    # The tier rules travel inside the same file, so endpoints get one file.
    policy["tool_sets"] = rules.get("tool_sets") or {}
    policy["unlisted"] = rules.get("unlisted") or {"rules": [{"match": "*", "action": "allow"}]}
    policy["tiers"] = tiers
    # Lets MDM drift checks and `--explain` tell which build a machine has.
    body = json.dumps([policy["tool_sets"], policy["unlisted"], tiers], sort_keys=True).encode()
    policy["version"] = {
        "built_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "id": hashlib.sha256(body).hexdigest()[:16],
    }

    with open(dst, "w", encoding="utf-8") as f:
        json.dump(policy, f, indent=2)
        f.write("\n")
    print(f"\nWrote {dst} ({'plain' if plain else 'hashed'}, id {policy['version']['id']}): "
          + ", ".join(f"{len(urls[t])} {t}" for t in tier_names))
    if failed:
        # Don't silently ship a policy that is missing a restricted repo.
        sys.exit(1)


if __name__ == "__main__":
    main()
