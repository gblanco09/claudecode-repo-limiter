"""Managed PreToolUse + UserPromptSubmit hook the policyHelper adds to every profile.

The helper fixes a session's settings from the repo it STARTED in. This hook stops the
session from then working on a repo that needs a stricter profile (absolute paths,
--add-dir, cd in Bash, a Grep over a folder holding such a repo), and, for profiles with
confine_to_repo, from touching anything outside the session's own repo. For profiles with
allowed_permission_modes it also blocks prompts and tool calls in any other mode, since
permissions.defaultMode is only the starting mode (--permission-mode / Shift+Tab change it).

The session's profile comes from CRG_SESSION_* env vars set by the managed `env` the
helper emitted; managed env overrides the user's shell env, so they can't be spoofed.
Missing vars mean the helper didn't run: blocked (fail-closed).
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import helper  # noqa: E402
guard = helper.guard


EVENT = {"name": "PreToolUse"}


def deny(reason):
    if EVENT["name"] == "UserPromptSubmit":
        print(json.dumps({"decision": "block", "reason": reason}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    sys.exit(0)


def under(path, root):
    path, root = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def repo_of(folder):
    """Toplevel of the repo holding folder, or None outside any repo."""
    d = guard.resolve(folder, folder)
    return guard.git(d, "rev-parse", "--show-toplevel")[0] if guard.find_git_marker(d) else None


SHELL_TOOLS = {"Bash", "PowerShell"}


def repos_inside_repo(d, tool_name):
    """Repos nested in folder d, which is itself inside a repo.

    Another repo can sit inside one as a submodule, or as a clone in an untracked or
    ignored folder; a recursive tool run on d reaches it. git lists those folders
    collapsed (git status), so only they are scanned, not the whole tree. Ignored
    folders (node_modules...) can be huge: when one is too large to scan, shell tools
    are blocked (grep -r reads it) while Grep/Glob are not (ripgrep skips ignored files).
    """
    toplevel = guard.git(d, "rev-parse", "--show-toplevel")[0]
    found = []
    for line in guard.git(d, "ls-files", "-s", "--", "."):
        mode, _, rest = line.partition(" ")
        if mode == "160000":  # submodule gitlink
            found.append(os.path.join(toplevel, rest.split("\t", 1)[1]))
    out = guard.git(d, "status", "--porcelain=v1", "--untracked-files=normal", "--ignored=matching", "--", ".")
    for line in out:
        state, path = line[:2], line[3:].strip('"')
        if state not in ("??", "!!") or not path.endswith("/"):
            continue
        folder = os.path.join(toplevel, path.rstrip("/"))
        if os.path.exists(os.path.join(folder, ".git")):
            found.append(folder)
            continue
        try:
            found += guard.find_repos_below(folder, guard.SCAN_DEFAULTS)
        except guard.FolderTooLarge:
            if state == "??" or tool_name in SHELL_TOOLS:
                raise
    return found


def main():
    event = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    EVENT["name"] = event.get("hook_event_name", "PreToolUse")
    session_profile = os.environ.get("CRG_SESSION_PROFILE")
    session_repo = os.environ.get("CRG_SESSION_REPO") or None
    confine = os.environ.get("CRG_CONFINE_TO_REPO") == "1"
    if not session_profile:
        deny("[repo-settings] This session has no repository profile (the policyHelper "
             "didn't run). Restart Claude Code.")

    policy = helper.load_policy()
    if session_profile not in policy["profiles"]:
        deny(f"[repo-settings] Unknown session profile {session_profile!r}: the policy "
             "changed since this session started. Restart Claude Code.")
    allowed_modes = [m for m in os.environ.get("CRG_ALLOWED_MODES", "").split(",") if m]
    mode = event.get("permission_mode")
    if allowed_modes and mode not in allowed_modes:
        deny(f"[repo-settings] The '{session_profile}' profile of this repository allows only "
             f"these permission modes: {', '.join(allowed_modes)}. This session is in '{mode}': "
             "switch mode (Shift+Tab) or restart without --permission-mode.")
    if EVENT["name"] != "PreToolUse":
        sys.exit(0)
    rank = lambda name: helper.rank(policy, name)  # noqa: E731
    session_rank = rank(session_profile)
    max_rank = max(rank(n) for n in policy["profiles"])
    cwd = event.get("cwd") or os.getcwd()
    allowed_extra = [p for p in (event.get("scratchpad_dir"),) if p]
    if confine and not session_repo:
        # The helper couldn't tell which repo the session started in (session_cwd failed,
        # e.g. a renamed claude binary, or git failed). Skipping confinement would leave
        # the strictest profile the least confined, so confine to the repo holding the
        # session folder instead, and refuse to work outside any repo.
        session_repo = repo_of(os.environ.get("CRG_SESSION_CWD") or cwd)
        if not session_repo:
            deny(f"[repo-settings] This session uses the '{session_profile}' profile, which "
                 "confines Claude Code to one repository, but its folder isn't inside one. "
                 "Start Claude Code inside the repository you want to work on.")

    tool_name = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    # The cwd is always checked; it is scanned for nested repos only when the tool can
    # act on all of it: a shell command, or Grep/Glob without an explicit path.
    cwd_recursive = tool_name in SHELL_TOOLS or (tool_name in ("Grep", "Glob") and not tool_input.get("path"))
    targets = [(cwd, cwd_recursive)] + [(p, True) for p in guard.collect_paths(tool_name, tool_input)]
    for raw, may_scan in targets:
        d = guard.resolve(raw, cwd)
        if confine and not under(d, session_repo) \
                and not any(under(d, a) for a in allowed_extra):
            deny(f"[repo-settings] This session uses the '{session_profile}' profile, which "
                 f"confines Claude Code to {session_repo}. '{raw}' is outside it.")
        found = [helper.classify_folder(d, policy)]
        if may_scan and guard.is_folder_target(raw, cwd):
            try:
                below = (guard.find_repos_below(d, guard.SCAN_DEFAULTS) if guard.find_git_marker(d) is None
                         else repos_inside_repo(d, tool_name))
                found += [helper.classify_folder(r, policy) for r in below]
            except guard.FolderTooLarge as e:
                if session_rank < max_rank:
                    deny(f"[repo-settings] Can't check '{raw}' for repositories that need a "
                         f"stricter profile ({e}).")
        for profile, repo in found:
            if rank(profile) > session_rank:
                deny(f"[repo-settings] {repo} requires the '{profile}' settings profile, but "
                     f"this session was started with '{session_profile}'. Open a new Claude Code "
                     f"session inside {repo} to work on it.")
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # fail-closed
        deny(f"[repo-settings] Could not verify this call: {e}")
