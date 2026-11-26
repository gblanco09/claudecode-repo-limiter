#!/usr/bin/env python3
"""
Claude Code hook: restrict interaction with repositories by classification tier.

Deployed through managed-settings.json for the PreToolUse and UserPromptSubmit
events. On every tool call it works out which local paths the tool would touch,
finds the git repository that owns each path, and identifies that repository by
its git identity rather than its folder name:

  * remote URLs (fetch, push and insteadOf-rewritten), normalized so ssh/https
    variants of the same repo compare equal
  * root commit SHAs, which survive `git remote set-url`, removing remotes,
    renaming or moving the folder

Each repo in the policy belongs to one tier. What a tier allows comes from the
policy too (admin/policy/guard-tiers.json, built into critical-repos.json): for
each tier, whether prompts pass and an ordered list of rules {match, action}.
The first rule whose match fits the tool call decides: allow, ask (the user must
approve) or deny. Matches are "*", a tool name or glob ("mcp__jira__*"), or
"@set", a named tool set of the policy. A Bash/PowerShell call is in a set only
when every part of the command is one of the set's commands (commands with
their own checks, like git or sed, must also pass them), with no output
redirection or command substitution. No matching rule means deny.

When a call touches several repos (or a submodule of a tiered superproject),
each one's tier decides and the strictest decision wins (deny > ask > allow).
Repos in no tier follow the "unlisted" rules. A policy without rules (older
builds) gets the built-in tiers: high (reads pass, the rest is denied), medium
(reads pass, the rest asks), low (reads and file edits pass, the rest asks).

Config is read ONLY from critical-repos.json next to this script, so it inherits
the admin-only permissions of the managed settings directory. There is
deliberately no env-var / CLI override, since that would be a bypass.

Policies built by build_policy.py store only salted scrypt hashes of the repo
identities ("hash" section), so the file on developer machines doesn't reveal
which repos are listed. Unhashed policies (plain URLs / SHAs) still load.

`block_critical_repos.py --explain [PATH]` prints the tier the guard assigns to
the repo at PATH (read-only diagnostic for admins and helpdesk).
"""

import contextvars
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.parse

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "critical-repos.json")
GIT_TIMEOUT = 10

# The built-in tiers, most restrictive first: what a policy without its own tier
# definitions gets. A policy with guard-tiers defines any tier names it wants.
TIERS = ("high", "medium", "low")
# Rule actions, mildest first: when several repos are touched, the last one wins.
ACTIONS = ("allow", "ask", "deny")
PROMPT_ACTIONS = ("allow", "deny")  # a prompt can't be sent to the user for approval
DEFAULT_MESSAGES = {
    "high": "This repository is classified as High. Claude Code may only read it; "
            "changes and commands that write are blocked.",
    "medium": "This repository is classified as Medium. Changes and commands that "
              "write need your explicit approval.",
    "low": "This repository is classified as Low. Claude Code may read and edit files; "
           "commands and other tools that write need your explicit approval.",
}
# File-editing tools the built-in low tier allows (Bash/PowerShell writes still ask).
EDIT_TOOLS = ("Edit", "MultiEdit", "NotebookEdit", "Write")

SHELL_TOOLS = {"Bash", "PowerShell"}
# Keys in tool_input that carry a filesystem path, relative ones included. Values
# under any other key are still checked when they look like a path (see
# collect_paths): MCP tools name them freely (target, destination, source, to...).
PATH_KEY_RE = re.compile(r"(path|file|dir|directory|cwd|root|folder)s?$", re.IGNORECASE)
# Free-text fields of built-in tools: code, regexes or prose, never a target.
FREE_TEXT_KEYS = {
    "Write": {"content"}, "Edit": {"old_string", "new_string"},
    "MultiEdit": {"old_string", "new_string"}, "NotebookEdit": {"new_source"},
    "Grep": {"pattern"}, "Bash": {"command", "description"},
    "PowerShell": {"command", "description"},
}

# Tools that never modify files: the "read" tool set of the built-in tiers (and
# the starting point of admin/policy/guard-tiers.json). Tools that spawn work
# (Agent, Skill) are listed because every tool call they make goes through this
# hook again.
READ_ONLY_TOOLS = {
    "Read", "Grep", "Glob", "LS", "NotebookRead", "WebFetch", "WebSearch",
    "ToolSearch", "TodoWrite", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate",
    "TaskOutput", "AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "Agent",
    "Task", "SendMessage", "ListAgents", "Skill", "mcp__ide__getDiagnostics",
}


# --------------------------------------------------------------------------- #
# Result helpers
# --------------------------------------------------------------------------- #

def deny(reason):
    # Exit code 2 blocks the tool call / prompt in every permission mode
    # (including bypassPermissions) and feeds stderr back to Claude/the user.
    sys.stderr.write(reason + "\n")
    sys.exit(2)


def ask(reason):
    # Forces a permission prompt; the reason is shown to the user in it.
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


def allow():
    sys.exit(0)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def normalize_remote(url):
    """Reduce a git remote URL to 'host/owner/repo' in lowercase.

    git@github.com:Acme/Payments.git        -> github.com/acme/payments
    https://user@github.com/acme/payments/  -> github.com/acme/payments
    ssh://git@github.com:22/acme/payments   -> github.com/acme/payments
    """
    u = url.strip().lower()
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", u)   # scheme
    u = re.sub(r"^[^@/]+@", "", u)                # user@ / user:token@
    # scp-like syntax host:path  (but not host:port/path)
    m = re.match(r"^([^/:]+):(?!\d+/)(.*)$", u)
    if m:
        u = m.group(1) + "/" + m.group(2)
    u = re.sub(r"^([^/:]+):\d+/", r"\1/", u)      # strip :port
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return u


def hash_identity(kind, value, params):
    """Salted scrypt hash of one repo identity ("remote" URL or "root" commit).

    The kind prefix keeps a URL and a SHA from ever colliding. Slow on purpose:
    URLs are guessable, so this makes testing candidate names expensive.
    """
    return hashlib.scrypt(f"{kind}:{value}".encode("utf-8"),
                          salt=bytes.fromhex(params["salt"]), n=params["n"],
                          r=params["r"], p=params["p"], dklen=32).hex()


def default_rules():
    """The built-in tiers as policy rules (critical-repos.json without "tool_sets")."""
    return {
        "tool_sets": {"read": {"tools": sorted(READ_ONLY_TOOLS), "commands": sorted(READ_COMMANDS)},
                      "edit": {"tools": list(EDIT_TOOLS), "writes": True}},
        "unlisted": {"rules": [{"match": "*", "action": "allow"}]},
        "tiers": {
            "high": {"rules": [{"match": "@read", "action": "allow"}, {"match": "*", "action": "deny"}]},
            "medium": {"rules": [{"match": "@read", "action": "allow"}, {"match": "*", "action": "ask"}]},
            "low": {"rules": [{"match": "@read", "action": "allow"}, {"match": "@edit", "action": "allow"},
                              {"match": "*", "action": "ask"}]},
        },
    }


def check_rules(tiers, tool_sets, unlisted):
    """Structural errors in tier rules, as a list of messages (empty when valid).

    The guard refuses a policy with any of these (fail-closed); the admin tools
    run the same check, plus warnings, before anything ships.
    """
    errors = []
    if not isinstance(tool_sets, dict):
        return ["tool_sets must be an object"]
    for name, ts in tool_sets.items():
        if not isinstance(ts, dict) or set(ts) - {"tools", "commands", "writes", "description"}:
            errors.append(f"tool set '{name}': only \"tools\", \"commands\", \"writes\" and \"description\" are allowed")
            continue
        for key in ("tools", "commands"):
            if not all(isinstance(v, str) and v for v in ts.get(key, [])):
                errors.append(f"tool set '{name}': {key} must be a list of names")
    for where, t in [("unlisted", unlisted)] + [(f"tier '{n}'", t) for n, t in tiers.items()]:
        if not isinstance(t, dict):
            errors.append(f"{where} must be an object")
            continue
        if t.get("prompt", "allow") not in PROMPT_ACTIONS:
            errors.append(f"{where}: prompt must be one of {', '.join(PROMPT_ACTIONS)}")
        rules = t.get("rules")
        if not isinstance(rules, list) or not rules:
            errors.append(f"{where}: needs a non-empty \"rules\" list")
            continue
        for i, r in enumerate(rules, 1):
            if not isinstance(r, dict) or not isinstance(r.get("match"), str) or not r["match"]:
                errors.append(f"{where}, rule {i}: needs \"match\" (\"*\", a tool name or glob, or \"@set\")")
                continue
            if r.get("action") not in ACTIONS:
                errors.append(f"{where}, rule {i}: action must be one of {', '.join(ACTIONS)}")
            if r["match"].startswith("@") and r["match"][1:] not in tool_sets:
                errors.append(f"{where}, rule {i}: unknown tool set {r['match']}")
    return errors


def load_config(path=CONFIG_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        hashed = cfg.get("hash")
        if hashed is not None:
            if hashed.get("algorithm") != "scrypt":
                raise ValueError(f"unsupported hash algorithm {hashed.get('algorithm')!r}")
            hash_identity("probe", "", hashed)  # bad parameters fail here, not mid-check
        if "blocked_remotes" in cfg or "blocked_root_commits" in cfg:
            # Pre-tier format: its repos were the removed "critical" tier, which no
            # tier here stands for, so refuse it rather than leave them unprotected.
            raise ValueError("pre-tier policy format (blocked_remotes) is no longer supported; "
                             "rebuild it with tools/build.py")
        raw = cfg.get("tiers") or {}
        if "tool_sets" in cfg:
            # Tiers defined by the policy, in its order (the first match wins when
            # a repo is listed in more than one tier).
            names = list(raw)
            rules = {"tool_sets": cfg["tool_sets"], "unlisted": cfg.get("unlisted"),
                     "tiers": {n: raw[n] for n in names}}
        else:
            # Older policy: the built-in tiers, plus any extra read-only tools. A tier
            # they don't define (the removed "critical") would leave its repos unlisted.
            unknown = sorted(set(raw) - set(TIERS))
            if unknown:
                raise ValueError(f"tier(s) {', '.join(unknown)} have no rules in this policy; "
                                 "rebuild it with tools/build.py")
            names = list(TIERS)
            rules = default_rules()
            rules["tool_sets"]["read"]["tools"] += list(cfg.get("read_only_tools", []))
        errors = check_rules(rules["tiers"], rules["tool_sets"], rules["unlisted"])
        if errors:
            raise ValueError("invalid tier rules: " + "; ".join(errors))
    except Exception as e:  # missing/corrupt config: fail closed
        deny(f"[critical-repo-guard] Cannot load policy {path}: {e}. "
             "Blocking all tool use until IT fixes the configuration.")
    tiers = {}
    for name in names:
        t = raw.get(name) or {}
        remotes = list(t.get("remotes", []))
        roots = list(t.get("root_commits", []))
        message = t.get("message")
        definition = rules["tiers"][name]
        tiers[name] = {
            # Hashed entries are compared as-is; plain ones are normalized.
            "remotes": {r.lower() if hashed else normalize_remote(r) for r in remotes},
            "root_commits": {c.strip().lower() for c in roots},
            "message": message or DEFAULT_MESSAGES.get(name)
                       or f"This repository is classified as {name.capitalize()}.",
            "prompt": definition.get("prompt", "allow"),
            "rules": definition["rules"],
        }
    tool_sets = {n: {"tools": list(ts.get("tools", [])),
                     "commands": {c.lower()[:-4] if c.lower().endswith(".exe") else c.lower()
                                  for c in ts.get("commands", [])}}
                 for n, ts in rules["tool_sets"].items()}
    unlisted = rules["unlisted"]
    return {
        "tiers": tiers,
        "order": names,
        "tool_sets": tool_sets,
        "unlisted": {"message": "This action isn't allowed by the organization's Claude Code policy.",
                     "prompt": unlisted.get("prompt", "allow"), "rules": unlisted["rules"]},
        "hash": hashed,
        "fail_closed": bool(cfg.get("fail_closed", True)),
        "scan": {**SCAN_DEFAULTS, **(cfg.get("scan") or {})},
    }


# --------------------------------------------------------------------------- #
# Git inspection
# --------------------------------------------------------------------------- #

def _git_env():
    # Drop GIT_* overrides (GIT_DIR, GIT_CONFIG_*, GIT_CEILING_DIRECTORIES...)
    # so the inspected repo can't be spoofed through the environment.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def git(cwd, *args):
    """Run git, return stdout lines. Raises on failure."""
    # git prints paths as UTF-8 on every platform; Windows' default codepage
    # would garble accented folder names (Ingeniería -> IngenierÃ­a).
    out = subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=GIT_TIMEOUT, env=_git_env(),
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or f"git {' '.join(args)} failed")
    return [l.strip() for l in out.stdout.splitlines() if l.strip()]


def find_git_marker(path):
    """Walk up from path; return the first directory containing .git, else None.

    Pure filesystem check so we only spawn git (and only apply fail-closed)
    when a repo actually exists.
    """
    d = path
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def repo_identity(toplevel):
    """Return (normalized remote URLs, root commit SHAs) for a repo."""
    remotes = set()
    names = set()
    try:
        for line in git(toplevel, "config", "--get-regexp", r"^remote\..*\.(url|pushurl)$"):
            key, _, value = line.partition(" ")
            remotes.add(normalize_remote(value))
            names.add(key.split(".")[1])
    except RuntimeError:
        pass  # no remotes configured: exit code 1, not an error for us
    for name in names:
        # Resolves url.<base>.insteadOf aliases to the real URL.
        try:
            for u in git(toplevel, "ls-remote", "--get-url", name):
                remotes.add(normalize_remote(u))
        except RuntimeError:
            pass

    roots = set()
    try:
        roots = {s.lower() for s in git(toplevel, "rev-list", "--max-parents=0", "--all")}
    except RuntimeError:
        pass  # empty repo with no commits
    return remotes, roots


def classify_repo(remotes, roots, cfg):
    """Return (tier, matched-by) for the most restrictive tier a repo is in, else None."""
    # Policy-side form of each local identity -> the readable local value.
    if cfg["hash"]:
        remote_keys = {hash_identity("remote", r, cfg["hash"]): r for r in remotes}
        root_keys = {hash_identity("root", c, cfg["hash"]): c for c in roots}
    else:
        remote_keys = {r: r for r in remotes}
        root_keys = {c: c for c in roots}
    for name in cfg["order"]:
        t = cfg["tiers"][name]
        hit = sorted(remote_keys[k] for k in remote_keys.keys() & t["remotes"])
        if hit:
            return name, f"remote {hit[0]}"
        hit = sorted(root_keys[k] for k in root_keys.keys() & t["root_commits"])
        if hit:
            return name, f"root commit {hit[0][:12]}"
    return None


def check_repo_chain(start_dir, cfg, checked):
    """Classify the repo owning start_dir and all its superprojects.

    Returns the list of (tier, reason) matches (empty when none is in a tier).
    """
    hits = []
    marker = find_git_marker(start_dir)
    while marker:
        toplevel = os.path.normcase(os.path.realpath(git(marker, "rev-parse", "--show-toplevel")[0]))
        if toplevel not in checked:
            hit = classify_repo(*repo_identity(toplevel), cfg)
            checked[toplevel] = (hit[0], f"{toplevel} ({hit[1]})") if hit else None
        if checked[toplevel]:
            hits.append(checked[toplevel])
        # Submodule? Then the superproject's tier applies too.
        sup = git(toplevel, "rev-parse", "--show-superproject-working-tree")
        if not sup:
            break
        marker = find_git_marker(sup[0])
    return hits


# A folder outside any repo (~/projects, the home folder...) can hold protected
# repos: a recursive tool (grep -r, Grep, rm -rf) run on it reaches them without
# ever naming a path inside them. So such folders are scanned downwards, and the
# strictest tier found applies. Limits keep the scan fast; a folder that can't be
# scanned completely within them is blocked (fail-closed).
SCAN_DEFAULTS = {"max_depth": 12, "max_dirs": 5000, "max_repos": 40, "max_seconds": 3.0}
# Big folders that tools manage and that don't hold checkouts. Matched on the
# folder name, case-insensitively.
SCAN_SKIP = {"appdata", "library", "$recycle.bin", "system volume information",
             "node_modules", "__pycache__", ".cache", ".npm", ".nuget", ".m2", ".gradle"}


class FolderTooLarge(Exception):
    pass


def _is_link(entry):
    try:
        return entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction())
    except OSError:
        return False


def find_repos_below(root, limits):
    """Return the repo folders below root (not descending into repos).

    Raises FolderTooLarge when root can't be scanned completely within limits.
    """
    import time
    deadline = time.monotonic() + limits["max_seconds"]
    repos, seen, queue = [], {os.path.normcase(root)}, [(root, 0)]
    while queue:
        folder, depth = queue.pop(0)
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue  # unreadable for this user: Claude can't reach into it either
        for e in entries:
            try:
                if not e.is_dir() or e.name.lower() in SCAN_SKIP:
                    continue
            except OSError:
                continue
            path = os.path.realpath(e.path) if _is_link(e) else e.path
            key = os.path.normcase(path)
            if key in seen:
                continue
            seen.add(key)
            if len(seen) > limits["max_dirs"] or time.monotonic() > deadline:
                raise FolderTooLarge(f"more than {limits['max_dirs']} folders or "
                                     f"{limits['max_seconds']}s to scan")
            if os.path.exists(os.path.join(path, ".git")):
                repos.append(path)
                if len(repos) > limits["max_repos"]:
                    raise FolderTooLarge(f"more than {limits['max_repos']} repositories")
            elif depth + 1 < limits["max_depth"]:
                queue.append((path, depth + 1))
            else:
                raise FolderTooLarge(f"folders nested deeper than {limits['max_depth']} levels")
    return repos


def check_repos_below(folder, cfg, checked):
    """The (tier, reason) matches of the repos inside folder (empty when none)."""
    from concurrent.futures import ThreadPoolExecutor
    repos = find_repos_below(folder, cfg["scan"])
    if not repos:
        return []
    hits = []
    with ThreadPoolExecutor(max_workers=min(8, len(repos))) as pool:
        for found in pool.map(lambda r: check_repo_chain(r, cfg, checked), repos):
            hits += [(tier, f"{reason}, inside {folder}") for tier, reason in found]
    return hits


# --------------------------------------------------------------------------- #
# Path extraction
# --------------------------------------------------------------------------- #

MSYS_DRIVE_RE = re.compile(r"^/(?:cygdrive/|mnt/)?([a-zA-Z])(?=/|$)")


def to_native(p):
    """On Windows, turn Git Bash/Cygwin/WSL drive paths (/c/x, /cygdrive/c/x,
    /mnt/c/x) into C:/x. Python would otherwise read /c/x as C:\\c\\x, miss the
    repo and allow the call."""
    if os.name == "nt":
        p = MSYS_DRIVE_RE.sub(lambda m: m.group(1).upper() + ":", p)
    return p


def resolve(p, cwd):
    p = to_native(os.path.expandvars(os.path.expanduser(p.strip().strip("'\""))))
    cwd = to_native(cwd)
    if not os.path.isabs(p):
        p = os.path.join(cwd, p)
    p = os.path.realpath(p)  # follow symlinks/junctions into the real repo
    # Non-existent targets (e.g. Write of a new file): use nearest existing parent.
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p if os.path.isdir(p) else os.path.dirname(p)


def is_folder_target(raw, cwd):
    """True when raw names a folder (or a glob in one): the tool may act on
    everything below it. A file, or a new file to create, is not."""
    p = to_native(os.path.expandvars(os.path.expanduser(raw.strip().strip("'\""))))
    if any(c in p for c in "*?["):
        return True
    if not os.path.isabs(p):
        p = os.path.join(to_native(cwd), p)
    return os.path.isdir(os.path.realpath(p))


def classify_target(raw, cwd, cfg, checked, scanned):
    """The (tier, reason) matches for one path the call touches: the repo it is in
    (and its superprojects), or, for a folder outside any repo, every repo below it."""
    d = resolve(raw, cwd)
    hits = check_repo_chain(d, cfg, checked)
    if find_git_marker(d) is None and is_folder_target(raw, cwd):
        key = os.path.normcase(d)
        if key not in scanned:
            scanned[key] = check_repos_below(d, cfg, checked)
        hits = hits + scanned[key]
    return hits


def paths_from_command(command):
    """Best-effort extraction of path-like tokens from a shell command."""
    try:
        tokens = shlex.split(command, posix=(os.name != "nt"))
    except ValueError:
        tokens = command.split()
    found = []
    for t in tokens:
        # Split things like --output=dir/file or PowerShell -Path:dir
        for part in re.split(r"[=:](?=[./\\~$])", t):
            part = part.strip("'\"();|&<>")
            # Skip flags and URLs ("//host" would become a UNC lookup on Windows).
            if not part or part.startswith(("-", "//")) or "://" in part:
                continue
            if any(c in part for c in ("/", "\\")) or part.startswith(("~", ".", "$")) \
                    or re.match(r"^[a-zA-Z]:", part):
                found.append(part)
    return found


def from_file_uri(value):
    """file:///C:/x -> C:/x, file:///home/x -> /home/x, file://host/share -> //host/share."""
    if value[:7].lower() != "file://":
        return value
    rest = urllib.parse.unquote(value[7:])
    if rest.lower().startswith("localhost/"):
        rest = rest[len("localhost"):]
    if not rest.startswith("/"):
        return "//" + rest
    return rest[1:] if re.match(r"^/[a-zA-Z]:", rest) else rest


def looks_like_path(value):
    """A whole tool_input value that names a file, under a key we don't know.
    Same test as for shell words. A relative value without a separator stays
    inside the working directory, which is always checked."""
    if "\n" in value or len(value) > 4096:
        return False
    if value.startswith("//") or ("://" in value and value[:7].lower() != "file://"):
        return False  # URLs; "//host" would become a UNC lookup on Windows
    return (any(c in value for c in ("/", "\\")) or value.startswith(("~", ".", "$"))
            or bool(re.match(r"^[a-zA-Z]:", value)))


def collect_paths(tool_name, tool_input):
    paths = []
    if tool_name in SHELL_TOOLS:
        paths += paths_from_command(tool_input.get("command", ""))
    free_text = FREE_TEXT_KEYS.get(tool_name, set())

    def walk(obj, key=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, k)
        elif isinstance(obj, list):
            for v in obj:
                walk(v, key)
        elif isinstance(obj, str) and obj and key not in free_text and (
                (key and PATH_KEY_RE.search(key)) or looks_like_path(obj)):
            paths.append(from_file_uri(obj))

    walk(tool_input)
    return paths


# --------------------------------------------------------------------------- #
# Read-only classification of shell commands
# --------------------------------------------------------------------------- #

class NotReadOnly(Exception):
    pass


# The command names the current check accepts (a tool set's "commands"); the
# wrappers (timeout, xargs, env...) check their inner command against it too.
_ALLOWED_COMMANDS = contextvars.ContextVar("allowed_commands", default=None)


SEPARATORS = "|;&\n(){}"
HARMLESS_REDIRECT_TARGETS = {"/dev/null", "$null", "nul"}


class Word(str):
    """A command-line word that remembers whether it started with a quote."""
    quoted = False


def split_simple_commands(command, shell="Bash"):
    """Split a Bash/PowerShell command line into simple commands (lists of Words).

    Pipes, ;, &&, ||, &, newlines, parentheses and braces all start a new
    command, so commands inside subshells, script blocks and loops are checked
    too. Raises NotReadOnly for constructs that can run hidden commands or write
    files: $( ), backticks, process substitution and output redirection to
    anything other than null / another stream.

    PowerShell differences: a single & is the call operator (it runs what
    follows), so it becomes its own "&" word instead of a separator, and the =
    of a variable assignment becomes its own "=" word.
    """
    segments, words, buf = [], [], []
    quote = None
    started_quoted = False
    i, n = 0, len(command)

    def end_word():
        nonlocal started_quoted
        if buf:
            w = Word("".join(buf))
            w.quoted = started_quoted
            words.append(w)
            buf.clear()
        started_quoted = False

    def end_segment():
        end_word()
        if words:
            segments.append(words[:])
            words.clear()

    while i < n:
        c = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
        if quote == "'":
            if c == "'":
                quote = None
            else:
                buf.append(c)
            i += 1
            continue
        if c == "`" or (c == "$" and nxt == "("):
            raise NotReadOnly("command substitution")
        if quote == '"':
            if c == '"':
                quote = None
            else:
                buf.append(c)
            i += 1
            continue
        if c in "'\"":
            quote = c
            if not buf:
                started_quoted = True
        elif c == "&" and nxt == "&":                   # && chains commands
            end_segment()
            i += 2
            continue
        elif shell == "PowerShell" and c == "&" and nxt != ">":
            end_word()
            words.append(Word("&"))
        elif shell == "PowerShell" and c == "=" and nxt != "=" and buf and buf[0].startswith("$"):
            end_word()                                  # $x=..., $x+=..., ${env:X}=...
            words.append(Word("="))
        elif c == "$" and nxt == "{":                  # ${VAR}
            j = command.find("}", i)
            if j == -1:
                raise NotReadOnly("unbalanced ${")
            buf.append(command[i:j + 1])
            i = j + 1
            continue
        elif c in "<>" and nxt == "(":
            raise NotReadOnly("process substitution")
        elif c == ">" or (c == "&" and nxt == ">"):
            # fd prefix such as 2> or *> belongs to the redirection, not a word
            if buf and all(ch.isdigit() or ch == "*" for ch in buf):
                buf.clear()
            end_word()
            i += 2 if c == "&" else 1
            if i < n and command[i] == ">":
                i += 1
            if i < n and command[i] == "&":            # 2>&1, >&2: stream to stream
                i += 1
                while i < n and (command[i].isdigit() or command[i] == "-"):
                    i += 1
                continue
            while i < n and command[i] in " \t":
                i += 1
            j = i
            while j < n and not command[j].isspace() and command[j] not in SEPARATORS + "<>":
                j += 1
            target = command[i:j].strip("'\"").lower()
            if target not in HARMLESS_REDIRECT_TARGETS:
                raise NotReadOnly(f"output redirection to '{command[i:j] or '?'}'")
            i = j
            continue
        elif c == "<":
            end_word()
        elif c in SEPARATORS:
            end_segment()
        elif c.isspace():
            end_word()
        else:
            buf.append(c)
        i += 1
    if quote:
        raise NotReadOnly("unbalanced quotes")
    end_segment()
    return segments


def _opt_name(arg):
    return arg.split("=", 1)[0].lower()


def reject_options(exact=(), short=""):
    """Validator rejecting options that write files or run programs.

    exact: option names matched exactly (with or without =value).
    short: single letters also caught inside clusters like -uo.
    """
    exact = {o.lower() for o in exact}

    def check(args):
        for a in args:
            if _opt_name(a) in exact or (
                    short and re.match(r"^-[A-Za-z]+$", a) and set(a[1:]) & set(short)):
                raise NotReadOnly(f"option {a} can write files or run programs")
    return check


def max_positionals(limit):
    def check(args):
        if len([a for a in args if not a.startswith("-")]) > limit:
            raise NotReadOnly(f"more than {limit} file argument(s) (the extra one is an output file)")
    return check


GIT_READ_SUBCOMMANDS = {
    "status", "log", "diff", "show", "blame", "annotate", "shortlog", "describe",
    "rev-parse", "rev-list", "ls-files", "ls-tree", "cat-file", "grep", "merge-base",
    "name-rev", "for-each-ref", "show-ref", "count-objects", "check-ignore",
    "check-attr", "var", "help", "version", "whatchanged", "diff-tree", "diff-files",
    "diff-index", "cherry", "range-diff", "show-branch", "verify-commit", "verify-tag",
}
# Subcommands that are read-only only in some forms: allowed first arguments.
GIT_READ_FORMS = {
    "remote": {None, "-v", "--verbose", "show", "get-url"},
    "stash": {"list", "show"},
    "worktree": {"list"},
    "notes": {None, "list", "show"},
    "reflog": {None, "show"},
    "submodule": {None, "status"},
}
# Case-sensitive: -P (--no-pager) is safe, but -p (--paginate) forces the pager,
# which runs a configurable program.
GIT_SAFE_GLOBAL_OPTS = {"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs",
                        "--no-replace-objects", "--bare", "--git-dir", "--work-tree"}
GIT_BRANCH_WRITE = {"-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy",
                    "-u", "--set-upstream-to", "--unset-upstream", "-f", "--force",
                    "--edit-description", "-t", "--track", "--no-track", "--create-reflog"}
GIT_TAG_WRITE = {"-d", "--delete", "-a", "--annotate", "-s", "--sign", "-u",
                 "--local-user", "-f", "--force", "-m", "--message", "-F", "--file",
                 "-e", "--edit"}
GIT_LIST_MODE = {"-l", "--list", "--contains", "--no-contains", "--merged",
                 "--no-merged", "--points-at", "--sort", "--format"}
GIT_CONFIG_READ = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"}
GIT_CONFIG_WRITE = {"--add", "--unset", "--unset-all", "--replace-all", "--rename-section",
                    "--remove-section", "-e", "--edit"}


def check_git(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C":
            i += 2
            continue
        # -c / --config-env / --exec-path can make git run arbitrary programs.
        if args[i].split("=", 1)[0] not in GIT_SAFE_GLOBAL_OPTS:
            raise NotReadOnly(f"git option {args[i]}")
        i += 1
    if i >= len(args):
        return
    sub, rest = args[i].lower(), args[i + 1:]
    for a in rest:
        if _opt_name(a) in ("--output", "--open-files-in-pager") or \
                (sub == "grep" and a.startswith("-O")):
            raise NotReadOnly(f"git {sub} {a} writes a file or runs a program")
    opts = {_opt_name(a) for a in rest if a.startswith("-")}
    positional = [a for a in rest if not a.startswith("-")]
    if sub in GIT_READ_SUBCOMMANDS:
        return
    if sub in GIT_READ_FORMS:
        if (rest[0].lower() if rest else None) in GIT_READ_FORMS[sub]:
            return
    elif sub in ("branch", "tag"):
        write = GIT_BRANCH_WRITE if sub == "branch" else GIT_TAG_WRITE
        # `git branch foo` / `git tag v1` create refs; with a list-mode flag the
        # positional args are just patterns or commits.
        if not opts & write and (not positional or opts & GIT_LIST_MODE):
            return
    elif sub == "config":
        if (opts & GIT_CONFIG_READ or (rest and rest[0] in ("get", "list"))) \
                and not opts & GIT_CONFIG_WRITE:
            return
    raise NotReadOnly(f"'git {sub}' is not a read-only git command")


def wrapper(opts_with_value=(), leading_positionals=0, reject=(), query_opts=()):
    """Validator for commands that run another command (timeout 10 git status).

    Skips the wrapper's own options and `leading_positionals` operands (timeout's
    duration), then checks the wrapped command like any other. `reject` lists
    options that write files; `query_opts` make it only look something up
    (command -v ls) without running anything.
    """
    def check(args):
        i = 0
        while i < len(args) and args[i].startswith("-") and args[i] != "-":
            if args[i] == "--":
                i += 1
                break
            name = args[i].split("=", 1)[0]
            if name in reject:
                raise NotReadOnly(f"option {args[i]} writes a file")
            if name in query_opts:
                return
            i += 2 if (args[i] in opts_with_value) else 1  # -n 5 / -n5 / --signal=KILL
        i += leading_positionals
        if i < len(args):  # with no command these just print something
            check_simple_command(args[i:], "Bash")
    return check


check_xargs = wrapper(opts_with_value={"-I", "-n", "-L", "-P", "-d", "-s", "-a", "-E"})


def check_env(args):
    """`env` alone prints the environment; `env [VAR=x] cmd` runs cmd."""
    args = [a for a in args if a not in ("-i", "--ignore-environment", "-0", "--null")]
    if any(a.startswith("-") for a in args):
        raise NotReadOnly("env option")
    check_simple_command(args, "Bash")  # VAR=x prefixes and the command are checked there


SED_PRINT_RE = re.compile(r"^(\d+|\$)(,(\d+|\$))?p$")


def check_sed(args):
    """Only `sed -n '<N>p' / '<N,M>p' [files]`: print a range of lines."""
    if len(args) < 2 or args[0] != "-n" or not SED_PRINT_RE.match(args[1]) \
            or any(a.startswith("-") for a in args[2:]):
        raise NotReadOnly("only `sed -n 'N,Mp' file` counts as a read")


def no_positionals(args):
    if any(not a.startswith("-") for a in args):
        raise NotReadOnly("argument would change a system setting")


# Variables that only change formatting/language, never which program runs.
# Anything else (GIT_EXTERNAL_DIFF, GIT_PAGER, GIT_CONFIG_*, PAGER, LESSOPEN,
# LD_PRELOAD, PATH...) can make a read command run another program.
SAFE_ENV_RE = re.compile(r"(LANG|LANGUAGE|LC_[A-Z]+|TZ|NO_COLOR|CLICOLOR(_FORCE)?|FORCE_COLOR|"
                         r"TERM|COLUMNS|LINES|GREP_COLORS?)", re.IGNORECASE)


def check_env_assignment(name):
    if not SAFE_ENV_RE.fullmatch(name):
        raise NotReadOnly(f"sets {name}, which can make a read command run another program")


# Command name (lowercase, no .exe) -> extra argument check, or None.
READ_COMMANDS = {
    # POSIX
    "ls": None, "cat": None, "head": None, "tail": None, "wc": None, "grep": None,
    "egrep": None, "fgrep": None, "pwd": None, "cd": None, "echo": None,
    "printf": None, "stat": None, "du": None, "df": None, "diff": None,
    "cmp": None, "which": None, "whoami": None, "basename": None,
    "dirname": None, "realpath": None, "readlink": None, "cut": None, "tr": None,
    "nl": None, "column": None, "tac": None, "rev": None, "md5sum": None,
    "sha1sum": None, "sha256sum": None, "sha512sum": None, "cksum": None,
    "true": None, "false": None, "test": None, "[": None, "printenv": None,
    "jq": None, "uname": None, "type": None,
    # From Claude Code's and Codex's read-only lists (see README).
    "expr": None, "id": None, "groups": None, "paste": None, "seq": None,
    "numfmt": None, "od": None, "hexdump": None, "strings": None, "ps": None,
    "nproc": None, "arch": None, "sleep": None, "whereis": None,
    "rg": reject_options(exact=["--pre", "--hostname-bin", "--search-zip", "-z"]),
    "find": reject_options(exact=["-exec", "-execdir", "-ok", "-okdir", "-delete",
                                  "-fprint", "-fprint0", "-fprintf", "-fls"]),
    "sort": reject_options(exact=["--output", "--compress-program"], short="o"),
    "uniq": max_positionals(1),
    "tree": reject_options(exact=["-o"]),
    "base64": reject_options(exact=["--output"], short="o"),
    "file": reject_options(exact=["-C", "--compile"]),
    "date": reject_options(exact=["--set", "-s"]),
    "hostname": no_positionals,
    "sed": check_sed,
    "git": check_git,
    "xargs": check_xargs,
    # Wrappers that run another command: the inner command is checked.
    "timeout": wrapper(opts_with_value={"-s", "--signal", "-k", "--kill-after"}, leading_positionals=1),
    "nice": wrapper(opts_with_value={"-n", "--adjustment"}),
    "stdbuf": wrapper(opts_with_value={"-i", "-o", "-e"}),
    "time": wrapper(opts_with_value={"-f", "--format"}, reject={"-o", "--output", "-a", "--append"}),
    "command": wrapper(query_opts={"-v", "-V"}),
    "builtin": wrapper(),
    "env": check_env,
    # PowerShell (cmdlets and their default aliases)
    "get-childitem": None, "gci": None, "dir": None, "get-content": None, "gc": None,
    "select-string": None, "sls": None, "get-item": None, "gi": None,
    "get-itemproperty": None, "gp": None, "test-path": None, "resolve-path": None,
    "rvpa": None, "get-location": None, "gl": None, "set-location": None, "sl": None,
    "chdir": None, "push-location": None, "pushd": None, "pop-location": None,
    "popd": None, "measure-object": None, "measure": None, "select-object": None,
    "select": None, "where-object": None, "where": None, "?": None,
    "sort-object": None, "group-object": None, "group": None, "format-table": None,
    "ft": None, "format-list": None, "fl": None, "format-wide": None, "fw": None,
    "out-string": None, "out-host": None, "write-output": None, "write-host": None,
    "compare-object": None, "compare": None, "get-filehash": None,
    "get-command": None, "gcm": None, "get-help": None, "convertto-json": None,
    "convertfrom-json": None, "get-date": None, "get-unique": None, "gu": None,
}

def check_simple_command(words, shell):
    if shell == "Bash":
        while words and re.match(r"^[A-Za-z_]\w*=", words[0]):  # VAR=value prefix
            check_env_assignment(words[0].split("=", 1)[0])
            words = words[1:]
    if not words:
        return
    cmd = words[0]
    if shell == "PowerShell":
        if cmd == "&":
            raise NotReadOnly("PowerShell call operator & runs a program")
        if getattr(cmd, "quoted", False) or re.fullmatch(r"-?\d+(\.\d+)?", cmd):
            return  # a literal value ('---', "text", 5) just prints itself
        if cmd.startswith("$"):
            # A bare expression just prints a value, but whatever follows an
            # assignment ($x = Remove-Item f) is a command and must be checked.
            if "=" in words:
                var = cmd[2:-1] if cmd.startswith("${") and cmd.endswith("}") else cmd[1:]
                if var.lower().startswith("env:"):  # $env:X = / ${env:X} =
                    check_env_assignment(var[4:])
                return check_simple_command(words[words.index("=") + 1:], shell)
            return
    if "/" in cmd or "\\" in cmd:
        # ./cat could be a script in the repo pretending to be a read command.
        raise NotReadOnly(f"runs a program by path ({cmd})")
    name = cmd.lower()
    if name.endswith(".exe"):
        name = name[:-4]
    allowed = _ALLOWED_COMMANDS.get()
    if name not in (READ_COMMANDS if allowed is None else allowed):
        raise NotReadOnly(f"'{cmd}' is not on the command list")
    if READ_COMMANDS.get(name):
        READ_COMMANDS[name](words[1:])  # its own checks apply whichever list allows it


def shell_command_is_read_only(command, shell, allowed=None):
    """Return (True, None) if every part of the command is an allowed command
    that passes its checks, else (False, why). allowed: lowercase command names
    (a tool set's "commands"); None means the built-in read-only list."""
    token = _ALLOWED_COMMANDS.set(allowed)
    try:
        if shell == "PowerShell":
            unquoted = re.sub(r"'[^']*'", "''", command)
            # .NET calls ([IO.File]::Delete(...), $f.Delete()) bypass cmdlet names.
            if "::" in unquoted or re.search(r"\.\s*[A-Za-z_]\w*\s*\(", unquoted):
                raise NotReadOnly("PowerShell method call")
        for words in split_simple_commands(command, shell):
            check_simple_command(words, shell)
    except NotReadOnly as e:
        return False, str(e)
    finally:
        _ALLOWED_COMMANDS.reset(token)
    return True, None


# --------------------------------------------------------------------------- #
# Tier rules
# --------------------------------------------------------------------------- #

def in_tool_set(set_name, tool_name, tool_input, cfg):
    """Return (True, None) if the call belongs to the tool set, else (False, why)."""
    ts = cfg["tool_sets"][set_name]
    if any(fnmatch.fnmatchcase(tool_name, p) for p in ts["tools"]):
        if tool_name in ("Agent", "Task") and tool_input.get("isolation"):
            return False, f"{tool_name} with isolation creates a git worktree"
        return True, None
    if tool_name in SHELL_TOOLS:
        if not ts["commands"]:
            return False, f"tool set '{set_name}' has no shell commands"
        ok, why = shell_command_is_read_only(tool_input.get("command", ""), tool_name, ts["commands"])
        return (True, None) if ok else (False, f"{why} of tool set '{set_name}'"
                                        if why.endswith("command list") else why)
    return False, f"{tool_name} is not in tool set '{set_name}'"


def tier_decision(tier, hook_event, tool_name, tool_input, cfg):
    """(action, why, whole_tier) for one tier's rules and this event. whole_tier is
    True when the tier refuses everything (prompts, or a first rule "*": deny)."""
    if hook_event != "PreToolUse":
        action = tier["prompt"]
        return action, "prompts are blocked here", action == "deny"
    misses = []
    for i, rule in enumerate(tier["rules"]):
        match = rule["match"]
        if match == "*":
            hit = True
        elif match.startswith("@"):
            hit, why = in_tool_set(match[1:], tool_name, tool_input, cfg)
            if not hit:
                misses.append(why)
        else:
            hit = fnmatch.fnmatchcase(tool_name, match)
        if hit:
            why = "; ".join(misses) or f"rule \"{match}\" matches {tool_name or 'this call'}"
            return rule["action"], why, (i == 0 and match == "*")
    return "deny", "; ".join(misses + ["no rule matches, so it is denied"]), False


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    try:
        # Claude Code sends UTF-8. Read bytes: Python's default stdin decoding on
        # Windows is the ANSI codepage, which garbles accented paths. utf-8-sig
        # also drops the byte-order mark PowerShell can prepend when piping.
        event = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except Exception as e:
        deny(f"[critical-repo-guard] Could not parse hook input: {e}")

    cfg = load_config()
    cwd = event.get("cwd") or os.getcwd()
    hook_event = event.get("hook_event_name", "PreToolUse")
    tool_name = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}

    # The session's working directory is always checked, so any tool
    # (including ones whose inputs we can't parse) is covered inside a tiered repo.
    targets = [cwd]
    if hook_event == "PreToolUse":
        targets += collect_paths(tool_name, tool_input)

    checked, scanned = {}, {}
    worst = None        # (action, tier dict, reason, why, whole_tier) of the strictest decision
    unlisted = False    # some target is in no tier: the "unlisted" rules apply too

    def decide(tier, reason):
        nonlocal worst
        action, why, whole = tier_decision(tier, hook_event, tool_name, tool_input, cfg)
        rank = (ACTIONS.index(action), whole)  # a tier that refuses everything explains best
        if worst is None or rank > (ACTIONS.index(worst[0]), worst[4]):
            worst = (action, tier, reason, why, whole)

    def block(tier, reason, why, whole):
        if whole:
            deny(f"[critical-repo-guard] {tier['message']}\n"
                 f"Matched: {reason}\nDo not attempt to work around this restriction.")
        deny(f"[critical-repo-guard] {tier['message']}\nMatched: {reason}\nBlocked because: {why}.")

    for raw in targets:
        try:
            hits = classify_target(raw, cwd, cfg, checked, scanned)
        except FolderTooLarge as e:
            # Always blocked, whatever fail_closed says: the folder may hold a
            # protected repo that a recursive tool would reach.
            deny(f"[critical-repo-guard] Can't verify '{raw}': it is too large to check for "
                 f"protected repositories ({e}). Start Claude Code inside a repository or a "
                 "smaller folder.")
        except Exception as e:
            if cfg["fail_closed"]:
                deny(f"[critical-repo-guard] Could not verify repository for '{raw}': {e}. "
                     "Blocked because policy is fail-closed.")
            continue
        unlisted = unlisted or not hits
        for name, reason in hits:
            decide(cfg["tiers"][name], reason)
        if worst and worst[0] == "deny" and worst[4]:
            block(*worst[1:])  # nothing can explain it better: skip the remaining paths
    if unlisted:
        decide(cfg["unlisted"], "not in any tier")
    if worst and worst[0] == "deny":
        block(*worst[1:])

    if worst is None or worst[0] == "allow":
        # Prompts in tiers that allow them pass silently: enforcement happens per
        # tool call, so Claude needs no upfront context about the tier.
        allow()
    _, tier, reason, why, _ = worst
    ask(f"[critical-repo-guard] {tier['message']} Matched: {reason}. Needs approval because: {why}.")


def explain(path):
    """Print the tier the guard assigns to the repo at path. Changes nothing."""
    cfg = load_config()
    with open(CONFIG_PATH, encoding="utf-8") as f:
        version = json.load(f).get("version", {})
    print(f"Policy: {CONFIG_PATH} (built {version.get('built_at', '?')}, "
          f"id {version.get('id', '?')}, {'hashed' if cfg['hash'] else 'plain'})")
    d = resolve(path, os.getcwd())
    try:
        hits = classify_target(path, os.getcwd(), cfg, {}, {})
    except FolderTooLarge as e:
        print(f"BLOCKED: {d} is too large to check for protected repositories ({e})")
        return
    for tier, reason in hits:
        t = cfg["tiers"][tier]
        rules = ", ".join(f"{r['match']} -> {r['action']}" for r in t["rules"])
        print(f"{tier.upper()}: {reason}\n  prompts {t['prompt']}; rules: {rules}")
    if not hits:
        print("Not listed: " + (f"no protected repos in or below {d}" if not find_git_marker(d)
                                else f"no tier matches the repo at {d}"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--explain"]:
        explain(sys.argv[2] if len(sys.argv) > 2 else ".")
        sys.exit(0)
    try:
        main()
    except Exception as e:
        # A crash must never let a call through. (Register the hook with
        # "onFailure": "block" too, which also covers a missing interpreter.)
        deny(f"[critical-repo-guard] Internal error: {type(e).__name__}: {e}. "
             "Blocked because policy is fail-closed.")
