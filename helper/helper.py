"""policyHelper: per-repository managed settings for Claude Code.

Claude Code runs this (through crg-policy-helper.exe on Windows) before the first prompt
and applies the {"managedSettings": ...} it prints as the session's ONLY managed policy.

  1. Find the folder the session started in (session_cwd: read from the claude process
     itself, never from environment variables the user controls).
  2. Identify the repo owning that folder (and its superprojects) by normalized remote
     URL or root commit, with the critical-repo-guard's code and hashed policy:
       - a per-repo entry in repo-settings.json -> that entry's profile (always wins)
       - else its tier in critical-repos.json  -> tier_profiles[tier] (default: profiles/<tier>.json)
     default_profile if nothing matches, unknown_profile if the folder can't be determined.
  3. Resolve the profile's "extends" chain, substitute ${CRG_HOME} / ${CRG_PYTHON} / ${CRG_GUARD},
     add the session guard hook and the CRG_SESSION_* env vars, and print it.

Profiles merge recursively: objects merge key by key, any other value replaces the
inherited one, and a key ending in "+" appends to the inherited list instead
("allowedMcpServers+": [...] widens the baseline allowlist).

Install layout (everything admin-only):
  <CRG_HOME>/crg-policy-helper.exe, launcher.cfg, python/
  <CRG_HOME>/helper/helper.py, session_cwd.py, session_guard.py,
                    block_critical_repos.py, critical-repos.json
  <CRG_HOME>/policy/repo-settings.json

Any error loading the policy exits non-zero, so Claude Code refuses to start.
"""
import copy
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CRG_HOME = os.path.dirname(HERE)
POLICY_PATH = os.path.join(CRG_HOME, "policy", "repo-settings.json")
sys.path.insert(0, HERE)
import block_critical_repos as guard  # noqa: E402
from session_cwd import session_cwd  # noqa: E402


def fail(msg):
    sys.stderr.write("[repo-settings policyHelper] " + msg + "\n")
    sys.exit(1)


def log_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "Library", "Logs")
    return os.path.join(base, "ClaudeCode", "repo-settings", "decisions.jsonl")


def load_policy(path=POLICY_PATH):
    """repo-settings.json plus the guard's tier config, validated."""
    with open(path, encoding="utf-8") as f:
        policy = json.load(f)
    profiles = policy["profiles"]
    for key in ("default_profile", "unknown_profile"):
        if policy.get(key) not in profiles:
            raise ValueError(f"{key} names an unknown profile")
    # The guard exits the process (deny) if its own policy can't be loaded.
    policy["_guard"] = guard.load_config()
    for tier, name in (policy.get("tier_profiles") or {}).items():
        if tier not in policy["_guard"]["order"] or name not in profiles:
            raise ValueError(f"tier_profiles: bad mapping {tier!r} -> {name!r}")
    hashed = policy.get("hash")
    if hashed:
        guard.hash_identity("probe", "", hashed)
    for entry in policy.get("repos", []):
        if entry.get("profile") not in profiles:
            raise ValueError(f"repo entry uses unknown profile {entry.get('profile')!r}")
        entry["_remotes"] = {r.lower() if hashed else guard.normalize_remote(r) for r in entry.get("remotes", [])}
        entry["_roots"] = {c.strip().lower() for c in entry.get("root_commits", [])}
    for name in profiles:
        resolve_profile(policy, name)  # catches cycles and bad "extends" at load time
    return policy


def deep_merge(base, over):
    """New dict: base with over merged in. Never shares lists or dicts with its inputs,
    so callers can extend the result (build_settings adds hooks) without touching the policy."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        v = copy.deepcopy(v)
        if k.endswith("+"):
            k = k[:-1]
            out[k] = list(out.get(k, [])) + list(v)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def resolve_profile(policy, name, seen=()):
    if name in seen:
        raise ValueError(f"profile cycle: {' -> '.join(seen + (name,))}")
    if name not in policy["profiles"]:
        raise ValueError(f"unknown profile {name!r}")
    p = policy["profiles"][name]
    base = resolve_profile(policy, p["extends"], seen + (name,)) if p.get("extends") else {}
    return deep_merge(base, p.get("settings", {}))


def rank(policy, name):
    return policy["profiles"][name].get("rank", 0)


def profile_of_repo(remotes, roots, policy):
    """The profile a repo gets, or None (the caller then uses default_profile).

    A per-repo entry (repo-profiles.txt) always wins over the repo's tier profile, whatever
    their ranks: that is how an admin gives a repo settings other than its tier's. A repo
    under several per-repo entries gets the highest-ranked of them.
    """
    hashed = policy.get("hash")
    keyed_remotes = {guard.hash_identity("remote", r, hashed) for r in remotes} if hashed else set(remotes)
    keyed_roots = {guard.hash_identity("root", c, hashed) for c in roots} if hashed else set(roots)
    own = [entry["profile"] for entry in policy.get("repos", [])
           if entry["_remotes"] & keyed_remotes or entry["_roots"] & keyed_roots]
    if own:
        return max(own, key=lambda n: rank(policy, n))
    hit = guard.classify_repo(remotes, roots, policy["_guard"])
    if hit and hit[0] in (policy.get("tier_profiles") or {}):
        return policy["tier_profiles"][hit[0]]
    return None


def classify_folder(folder, policy):
    """Return (profile, repo toplevel or None) for a folder (its repo and superprojects)."""
    best, best_repo, first_repo = None, None, None
    marker = guard.find_git_marker(folder)
    while marker:
        toplevel = os.path.realpath(guard.git(marker, "rev-parse", "--show-toplevel")[0])
        first_repo = first_repo or toplevel
        p = profile_of_repo(*guard.repo_identity(toplevel), policy)
        if p and (best is None or rank(policy, p) > rank(policy, best)):
            best, best_repo = p, toplevel
        sup = guard.git(toplevel, "rev-parse", "--show-superproject-working-tree")
        if not sup:
            break
        marker = guard.find_git_marker(sup[0])
    return (best or policy["default_profile"]), (best_repo or first_repo)


def substitute(obj):
    if isinstance(obj, str):
        return (obj.replace("${CRG_GUARD}", os.path.join(HERE, "block_critical_repos.py"))
                .replace("${CRG_HOME}", CRG_HOME).replace("${CRG_PYTHON}", sys.executable))
    if isinstance(obj, list):
        return [substitute(v) for v in obj]
    if isinstance(obj, dict):
        return {k: substitute(v) for k, v in obj.items()}
    return obj


def build_settings(policy, profile, repo, cwd, substitute_paths=True):
    settings = resolve_profile(policy, profile)
    meta = policy["profiles"][profile]
    settings.setdefault("env", {}).update({
        "CRG_SESSION_PROFILE": profile,
        "CRG_SESSION_REPO": repo or "",
        "CRG_SESSION_CWD": cwd or "",
        "CRG_CONFINE_TO_REPO": "1" if meta.get("confine_to_repo") else "0",
        # permissions.defaultMode only sets the starting mode (--permission-mode and
        # Shift+Tab change it); the session guard enforces this list instead.
        "CRG_ALLOWED_MODES": ",".join(meta.get("allowed_permission_modes") or []),
    })
    # Every profile gets the session guard: a session can't move on to a repo that
    # needs a stricter profile than the one it started with, nor leave its allowed modes.
    guard_hook = {"type": "command", "command": "${CRG_PYTHON}",
                  "args": ["-I", "${CRG_HOME}/helper/session_guard.py"], "timeout": 30, "onFailure": "block"}
    hooks = settings.setdefault("hooks", {})
    hooks.setdefault("PreToolUse", []).append({"matcher": "*", "hooks": [guard_hook]})
    hooks.setdefault("UserPromptSubmit", []).append({"hooks": [guard_hook]})
    return substitute(settings) if substitute_paths else settings


def main():
    try:
        policy = load_policy()
    except Exception as e:
        fail(f"cannot load policy {POLICY_PATH}: {e}")

    decision = {"time": datetime.datetime.now().isoformat(timespec="seconds"),
                "policy_id": (policy.get("version") or {}).get("id")}
    try:
        cwd, info = session_cwd()
        decision["session_cwd"] = cwd
        try:
            profile, repo = classify_folder(cwd, policy)
        except Exception as e:  # git failed on a repo: treat as unknown (strictest)
            profile, repo = policy["unknown_profile"], None
            decision["error"] = f"classify: {e}"
    except Exception as e:
        cwd, repo, profile = None, None, policy["unknown_profile"]
        decision["error"] = f"session_cwd: {e}"

    try:
        settings = build_settings(policy, profile, repo, cwd)
    except Exception as e:
        fail(f"cannot build profile {profile!r}: {e}")
    decision.update(profile=profile, repo=repo)

    if policy.get("log_decisions"):
        try:
            p = log_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(decision, ensure_ascii=False) + "\n")
        except OSError:
            pass
    sys.stdout.write(json.dumps({"managedSettings": settings}))


if __name__ == "__main__":
    main()
