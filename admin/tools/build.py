"""Admin tool: validates the policy/ folder and generates the policy files the endpoints get.

    python tools/build.py --check [--strict]    validate only, nothing cloned or written
    python tools/build.py --explain <url|dir>   which profile a repo gets, and its settings
    python tools/build.py --out <dir>           validate + write critical-repos.json and
                                                repo-settings.json (what CI publishes)
    --plain                       keep repo identities readable (debugging only)
    --strict                      treat warnings (typos, keys that can't apply) as errors

What the admin edits (policy/, never deployed as-is):
  critical-repos.txt   repos per tier ([critical] / [high] / [medium]), also read by the guard
  profiles/<name>.json one settings.json per profile, plus a "$profile" block:
                         extends, rank, confine_to_repo, allowed_permission_modes, description
  repo-profiles.txt    repos that get a profile of their own: URL under a [profile] header
  policy.json          default_profile, unknown_profile, tier_profiles, log_decisions
CRG_POLICY_DIR points the tool at another policy folder (the tests and the e2e kit use it).
CRG_LOGIC_DIR points it at a checkout of the logic repo (guard/ and helper/); by default, the
repo this file is in.

A tier's repos get the profile with the tier's name unless policy.json maps it elsewhere.
In profiles, objects merge with the inherited ones key by key, other values replace them,
and "key+": [...] appends to the inherited list.

Outputs, installed on each endpoint by the MDM (see developer/README.md):
  critical-repos.json  guard tiers, hashed (build_policy.py)      -> <CRG_HOME>/helper/
  repo-settings.json   profiles + hashed per-repo identities      -> <CRG_HOME>/policy/
"""
import argparse
import datetime
import difflib
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ADMIN = os.path.dirname(HERE)
POLICY_DIR = os.environ.get("CRG_POLICY_DIR") or os.path.join(ADMIN, "policy")
TIERS_FILE = os.path.join(POLICY_DIR, "critical-repos.txt")
REFERENCE = os.path.join(HERE, "settings-reference.md")
# The endpoint code (the guard's repo matching and the helper's profile merge are reused).
LOGIC_DIR = os.environ.get("CRG_LOGIC_DIR") or os.path.dirname(ADMIN)
GUARD_DIR = os.path.join(LOGIC_DIR, "guard")
HELPER_DIR = os.path.join(LOGIC_DIR, "helper")
sys.path[:0] = [HERE, GUARD_DIR, HELPER_DIR]
import block_critical_repos as guard  # noqa: E402
import build_policy  # noqa: E402
import helper  # noqa: E402

PROFILE_META = {"description", "extends", "rank", "confine_to_repo", "allowed_permission_modes"}
PERMISSION_MODES = {"default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions"}
# Reference keys a profile can't usefully set: the helper's output can't carry them.
DELIVERY_CONTROLS = {"policyHelper", "wslInheritsWindowsSettings", "managedSourcesBehavior",
                     "forceRemoteSettingsRefresh", "parentSettingsBehavior"}


class PolicyError(Exception):
    pass


def display(path):
    """Path for messages: relative to the admin folder when inside it, else absolute."""
    rel = os.path.relpath(os.path.abspath(path), ADMIN)
    return os.path.abspath(path) if rel.startswith("..") else rel


# --------------------------------------------------------------------------- #
# Loading the admin's files
# --------------------------------------------------------------------------- #

def load_profiles(policy_dir):
    profiles = {}
    files = sorted(glob.glob(os.path.join(policy_dir, "profiles", "*.json")))
    if not files:
        raise PolicyError(f"no profiles in {os.path.join(policy_dir, 'profiles')}")
    for path in files:
        name = os.path.splitext(os.path.basename(path))[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise PolicyError(f"{display(path)}: profile names may only use letters, digits, - and _")
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except ValueError as e:
            raise PolicyError(f"{display(path)}: invalid JSON: {e}")
        meta = data.pop("$profile", {})
        unknown = set(meta) - PROFILE_META
        if unknown:
            raise PolicyError(f"{display(path)}: unknown $profile keys {sorted(unknown)}; allowed: {sorted(PROFILE_META)}")
        if not isinstance(meta.get("rank", 0), int):
            raise PolicyError(f"{display(path)}: $profile.rank must be an integer")
        entry = {k: v for k, v in meta.items() if k != "description"}
        entry["settings"] = data
        entry["_file"] = display(path)
        profiles[name] = entry
    return profiles


def read_repo_profiles(path, profiles):
    """[profile] headers, one URL or path per line, optional root=<sha> tokens."""
    entries, profile = [], None
    if not os.path.exists(path):
        return entries
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.fullmatch(r"\[([A-Za-z0-9_-]+)\]", line)
            if m:
                profile = m.group(1)
                if profile not in profiles:
                    raise PolicyError(f"{display(path)}:{n}: [{profile}] is not a file in profiles/")
                continue
            if profile is None:
                raise PolicyError(f"{display(path)}:{n}: repo listed before any [profile] header")
            url, *extra = line.split()
            roots = []
            for tok in extra:
                if not re.fullmatch(r"root=[0-9a-fA-F]{40}", tok):
                    raise PolicyError(f"{display(path)}:{n}: unexpected {tok!r} (only root=<40-hex sha>)")
                roots.append(tok[5:].lower())
            entries.append({"profile": profile, "url": url, "root_commits": roots, "_line": f"{display(path)}:{n}"})
    return entries


def load_source(policy_dir=POLICY_DIR):
    profiles = load_profiles(policy_dir)
    with open(os.path.join(policy_dir, "policy.json"), encoding="utf-8") as f:
        top = json.load(f)
    guard_tiers, guard_tiers_path = build_policy.load_guard_tiers(policy_dir)
    tiers_file = os.path.join(policy_dir, "critical-repos.txt")
    listed, _ = build_policy.read_list(tiers_file)
    defined = list(guard_tiers.get("tiers") or {}) if isinstance(guard_tiers, dict) else []
    # Tiers the list uses without rules in guard-tiers.json still exist (with the
    # "unlisted" rules), after the defined ones.
    tiers = defined + [t for t in listed if t not in defined]
    tier_profiles = {t: t for t in tiers if t in profiles}
    tier_profiles.update(top.get("tier_profiles") or {})
    return {
        "tiers": tiers,
        "tiers_file": tiers_file,
        "listed_tiers": list(listed),
        "guard_tiers": guard_tiers,
        "guard_tiers_file": display(guard_tiers_path) if guard_tiers_path else "built-in guard tiers",
        "default_profile": top.get("default_profile", "baseline"),
        "unknown_profile": top.get("unknown_profile"),
        "tier_profiles": tier_profiles,
        "log_decisions": bool(top.get("log_decisions", False)),
        "profiles": profiles,
        "repos": read_repo_profiles(os.path.join(policy_dir, "repo-profiles.txt"), profiles),
    }


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def load_reference(path=REFERENCE):
    """{key: reason it can't apply per repo, or None} for every key in the settings reference."""
    txt = open(path, encoding="utf-8").read()
    secs = re.split(r"^### `([^`]+)`\s*$", txt, flags=re.M)
    ref = {}
    for i in range(1, len(secs), 2):
        key, body = secs[i], secs[i + 1]
        m = re.search(r"^\* \*\*Scope\*\*: (.*)$", body, flags=re.M)
        scope = re.sub(r"[\[\]`]|\(#scopes\)", "", m.group(1)).lower() if m else ""
        if body.strip().startswith("<Warning>"):
            reason = "is deprecated or removed"
        elif key.split(".")[0] in DELIVERY_CONTROLS:
            reason = "configures how managed settings are delivered (MDM / file), not a session"
        elif scope.startswith("global config"):
            reason = "lives in ~/.claude.json, not in settings"
        elif scope.startswith("user") and "managed" not in scope:
            reason = "is read from user settings only"
        else:
            reason = None
        ref[key] = reason
        # e.g. disableAutoMode: "Also accepted under `permissions` as `permissions.disableAutoMode`."
        for alias in re.findall(r"[Aa]lso accepted (?:under `[^`]+` )?as `([^`]+)`", body):
            ref.setdefault(alias, reason)
    return ref


def key_warnings(settings, ref, where, prefix=""):
    out = []
    for k, v in settings.items():
        k = k[:-1] if k.endswith("+") else k
        p = prefix + k
        has_children = any(d.startswith(p + ".") for d in ref)
        if p in ref:
            if ref[p]:
                out.append(f"{where}: '{p}' {ref[p]}; it won't apply per repo")
        elif not has_children:
            parent = prefix[:-1]
            pool = [d for d in ref if d.count(".") == p.count(".") and d.startswith(prefix)]
            close = difflib.get_close_matches(p, pool, n=1, cutoff=0.75)
            hint = f" Did you mean '{close[0]}'?" if close else ""
            what = f"under '{parent}'" if parent else "at the top level"
            out.append(f"{where}: unknown key '{p}' {what} (not in the settings reference).{hint}")
        if isinstance(v, dict) and has_children:
            out += key_warnings(v, ref, where, p + ".")
    return out


def validate(source, ref):
    """(errors, warnings, notes). Notes are information only: never fail --strict."""
    errors, warnings, notes = [], [], []
    profiles = source["profiles"]
    g_errors, g_warnings = build_policy.validate_guard_tiers(source["guard_tiers"])
    errors += [f"{source['guard_tiers_file']}: {e}" for e in g_errors]
    warnings += [f"{source['guard_tiers_file']}: {w}" for w in g_warnings]
    if not g_errors:
        _, t_warnings, t_notes = build_policy.add_listed_tiers(source["guard_tiers"], source["listed_tiers"])
        warnings += [f"{display(source['tiers_file'])}: {w}" for w in t_warnings]
        notes += t_notes
    for key in ("default_profile", "unknown_profile"):
        if source.get(key) not in profiles:
            errors.append(f"policy.json: {key} {source.get(key)!r} is not a file in profiles/")
    for tier, name in source["tier_profiles"].items():
        if tier not in source["tiers"]:
            errors.append(f"policy.json: tier_profiles has unknown tier {tier!r} (tiers: {', '.join(source['tiers'])})")
        elif name not in profiles:
            errors.append(f"policy.json: tier_profiles maps {tier!r} to missing profile {name!r}")
    tier_of_url = {guard.normalize_remote(u): t for t, us in
                   build_policy.read_list(source["tiers_file"], source["tiers"])[0].items() for u in us}
    for e in source["repos"]:
        tier = tier_of_url.get(guard.normalize_remote(e["url"]))
        tier_profile = source["tier_profiles"].get(tier, source["default_profile"]) if tier else None
        if tier and e["profile"] in profiles and tier_profile in profiles and \
                profiles[e["profile"]].get("rank", 0) < profiles[tier_profile].get("rank", 0):
            notes.append(f"{e['_line']}: {e['url']} is in tier [{tier}] but gets profile '{e['profile']}' "
                         f"(rank {profiles[e['profile']].get('rank', 0)}) instead of '{tier_profile}' "
                         f"(rank {profiles[tier_profile].get('rank', 0)}); the hook still applies [{tier}]'s rules")
    for tier in source["tiers"]:
        if tier not in source["tier_profiles"]:
            text = (f"tier [{tier}] has no profile (no profiles/{tier}.json, no tier_profiles entry): "
                    f"the policyHelper gives its repos '{source['default_profile']}'")
            close = difflib.get_close_matches(tier, list(profiles), n=1, cutoff=0.75)
            if close:
                warnings.append(f"{text}. Did you mean profiles/{close[0]}.json? Rename it to {tier}.json "
                                f"or map it in policy.json tier_profiles")
            else:
                notes.append(text)
    for name, p in profiles.items():
        try:
            helper.resolve_profile(source, name)
        except ValueError as e:
            errors.append(f"{p['_file']}: {e}")
        for m in p.get("allowed_permission_modes") or []:
            if m not in PERMISSION_MODES:
                errors.append(f"{p['_file']}: allowed_permission_modes has unknown mode {m!r}")
        warnings += key_warnings(p["settings"], ref, p["_file"])
    if source.get("unknown_profile") in profiles:
        top = max(profiles, key=lambda n: profiles[n].get("rank", 0))
        if profiles[source["unknown_profile"]].get("rank", 0) < profiles[top].get("rank", 0):
            warnings.append(f"policy.json: unknown_profile '{source['unknown_profile']}' is not the strictest "
                            f"profile ('{top}' ranks higher); sessions whose folder can't be determined get it")
    return errors, warnings, notes


# --------------------------------------------------------------------------- #
# Runtime policy (what the installed helper reads)
# --------------------------------------------------------------------------- #

def build_runtime(source, plain, clone=True):
    params = None if plain else {**build_policy.SCRYPT_PARAMS, "salt": os.urandom(16).hex()}
    enc = (lambda kind, v: v) if plain else (lambda kind, v: guard.hash_identity(kind, v, params))
    repos = []
    with tempfile.TemporaryDirectory() as tmp:
        for e in source["repos"]:
            remotes, roots = [e["url"]], list(e["root_commits"])
            if not roots and clone:
                try:
                    roots, redirect = build_policy.inspect_repo(e["url"], tmp)
                except subprocess.CalledProcessError as err:
                    raise PolicyError(f"{e['_line']}: cannot clone {e['url']}: {err.stderr.strip()}")
                if redirect:
                    remotes.append(redirect)
                print(f"ok      [{e['profile']}] {e['url']}  ->  {len(roots)} root commit(s)")
            repos.append({"profile": e["profile"],
                          "remotes": sorted({enc("remote", guard.normalize_remote(r)) for r in remotes}),
                          "root_commits": sorted({enc("root", c.lower()) for c in roots})})
    policy = {k: source[k] for k in ("default_profile", "unknown_profile", "tier_profiles", "log_decisions")}
    policy["profiles"] = {n: {k: v for k, v in p.items() if not k.startswith("_")} for n, p in source["profiles"].items()}
    policy["repos"] = repos
    if params:
        policy["hash"] = params
    policy["version"] = {
        "built_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "id": hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()[:16]}
    # Same code path as the installed helper: every profile must build, and building must
    # not change the policy that gets written (it once appended hooks to shared lists).
    snapshot = json.dumps(policy, sort_keys=True)
    for name in policy["profiles"]:
        helper.build_settings(policy, name, None, None, substitute_paths=False)
    if json.dumps(policy, sort_keys=True) != snapshot:
        raise PolicyError("internal: building a profile modified the policy")
    return policy


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def build_guard_policy(dst, plain):
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    subprocess.run([sys.executable, os.path.join(HERE, "build_policy.py"),
                    TIERS_FILE, dst] + (["--plain"] if plain else []), check=True)


# --------------------------------------------------------------------------- #
# --explain
# --------------------------------------------------------------------------- #

def explain(target, source):
    profiles = source["profiles"]
    rank = lambda n: profiles[n].get("rank", 0)  # noqa: E731
    why = None
    if os.path.isdir(target):
        marker = guard.find_git_marker(os.path.abspath(target))
        if not marker:
            print(f"{target} is not inside a git repository: sessions there get '{source['default_profile']}'.")
            name, why = source["default_profile"], ["not in a repo"]
            remotes, roots = set(), set()
        else:
            top = guard.git(marker, "rev-parse", "--show-toplevel")[0]
            remotes, roots = guard.repo_identity(top)
            print(f"Repository: {top}")
    else:
        remotes, roots = {guard.normalize_remote(target)}, set()
    print(f"Identity:   remotes {sorted(remotes) or '-'}; root commits {[r[:12] for r in sorted(roots)] or '-'}")

    tier_hit, own = None, []
    urls, _ = build_policy.read_list(TIERS_FILE, source["tiers"])
    for tier in source["tiers"]:  # in guard-tiers order: the first match wins, like the guard
        if remotes & {guard.normalize_remote(u) for u in urls[tier]}:
            p = source["tier_profiles"].get(tier)
            tier_hit = (p or source["default_profile"], f"tier [{tier}] in {display(TIERS_FILE)}")
            break
    for e in source["repos"]:
        if guard.normalize_remote(e["url"]) in remotes or roots & set(e["root_commits"]):
            own.append((e["profile"], e["_line"]))
    if own:
        # A line in repo-profiles.txt always wins over the tier's profile, whatever the ranks.
        name = max(own, key=lambda c: rank(c[0]))[0]
        why = [f"{c[1]} -> {c[0]}" for c in own]
        if tier_hit:
            why.append(f"{tier_hit[1]} -> {tier_hit[0]} (overridden by repo-profiles.txt; the hook still "
                       "applies this tier's rules)")
    elif tier_hit:
        name, why = tier_hit[0], [f"{tier_hit[1]} -> {tier_hit[0]}"]
    elif why is None:  # a repo (or URL) that matches nothing, including one with no remote or commits
        name, why = source["default_profile"], ["no tier or repo entry matches"]

    chain, n = [], name
    while n:
        chain.insert(0, n)
        n = profiles[n].get("extends")
    print("Matches:    " + "\n            ".join(why))
    print(f"Profile:    {name}   (inherits {' -> '.join(chain)}, rank {rank(name)})")
    meta = profiles[name]
    print(f"Guard:      confine_to_repo={bool(meta.get('confine_to_repo'))}; "
          f"allowed_permission_modes={meta.get('allowed_permission_modes') or 'any'}")
    if not os.path.isdir(target):
        print("Note:       matched by URL only; the installed helper also matches root commits, so forks and "
              "renamed copies of a listed repo get the same profile.")
    runtime = build_runtime(source, plain=True, clone=False)
    settings = helper.build_settings(runtime, name, "<repo>", "<session folder>", substitute_paths=False)
    print("\nManaged settings a session there receives:")
    print(json.dumps(settings, indent=2, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate only")
    mode.add_argument("--explain", metavar="URL_OR_DIR", help="show the profile and settings a repo gets")
    mode.add_argument("--out", metavar="OUT_DIR", help="write critical-repos.json + repo-settings.json")
    ap.add_argument("--strict", action="store_true", help="warnings are errors")
    ap.add_argument("--plain", action="store_true", help="don't hash repo identities (debugging)")
    args = ap.parse_args()
    try:
        source = load_source()
        errors, warnings, notes = validate(source, load_reference())
        for n in notes:
            print("NOTE    " + n, file=sys.stderr)
        for w in warnings:
            print("WARNING " + w, file=sys.stderr)
        for e in errors:
            print("ERROR   " + e, file=sys.stderr)
        if errors or (args.strict and warnings):
            sys.exit(f"\nPolicy NOT valid: {len(errors)} error(s), {len(warnings)} warning(s)"
                     f"{' (--strict)' if args.strict and warnings else ''}.")
        if args.explain:
            explain(args.explain, source)
        elif args.check:
            build_runtime(source, plain=True, clone=False)
            print(f"Policy valid: {len(source['profiles'])} profiles, {len(source['repos'])} repo entries, "
                  f"{len(warnings)} warning(s), {len(notes)} note(s).")
        elif args.out:
            build_guard_policy(os.path.join(args.out, "critical-repos.json"), args.plain)
            policy = build_runtime(source, args.plain)
            write_json(os.path.join(args.out, "repo-settings.json"), policy)
            print(f"Wrote {args.out}: critical-repos.json, repo-settings.json (policy {policy['version']['id']})")
        else:
            ap.error("pass --check, --explain <url|dir> or --out <dir>")
    except PolicyError as e:
        sys.exit(f"ERROR   {e}")


if __name__ == "__main__":
    main()
