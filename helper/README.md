# helper: the policyHelper (Claude Code managed settings per repository)

The guard ([`../guard`](../guard/README.md)) decides what Claude Code may **do** in each repository. repo-settings
decides which **settings** a session gets there: model, MCP servers, permissions, `env`,
`claudeMd`, minimum version... any key of the
[settings reference](https://code.claude.com/docs/en/settings-reference), enforced as managed
settings, so developers can't change them. A profile can **narrow or widen** the baseline
(for example, more MCP servers in one repo, fewer in another).

The policy lives in [`../admin/policy`](../admin/policy); **admins: start with
[../admin/README.md](../admin/README.md).** What ends up on an endpoint:
[`../developer/README.md`](../developer/README.md). Trying it on one machine:
[`../tests/local-install`](../tests/local-install/README.md).

## How it works

It uses Claude Code's native [`policyHelper`](https://code.claude.com/docs/en/settings-reference#policyhelper)
managed setting: an executable that Claude Code runs before the first prompt of every session,
whose output `{"managedSettings": {...}}` becomes **the session's only managed policy**
([managed-settings: compute the policy with a helper](https://code.claude.com/docs/en/managed-settings#compute-the-policy-with-a-helper-program)).

```
MDM ──► HKLM\SOFTWARE\Policies\ClaudeCode\Settings = { "policyHelper": { "path": "...\\crg-policy-helper.exe" } }
                         │
 claude starts ──► crg-policy-helper.exe ──► python\python.exe helper\helper.py      (all in Program Files)
                         │   1. the REAL working folder of the parent claude process (PEB / lsof), never env vars
                         │   2. the repo there, by remote URL or root commit (the guard's code + hashed policy):
                         │        tier in critical-repos.json → its profile  |  line in repo-profiles → that profile
                         │   3. profile = its repo-profiles line if any, else its tier's (then merged over baseline)
                         ▼
          the session's managed settings  (+ CRG_SESSION_* env + the guard and session_guard hooks)
                         │
 during the session ──► session_guard.py (PreToolUse "*" + UserPromptSubmit):
                         · a repo that needs a stricter profile → deny ("open claude inside that repo")
                         · confine_to_repo → nothing outside the session's repo
                         · allowed_permission_modes → prompts and tools blocked in other modes
```

Why it holds:
- Managed settings outrank everything a developer controls (`.claude/settings*.json`,
  `--settings`, `--model`, `ANTHROPIC_MODEL`); the helper output *is* the managed settings.
- The helper runs before the first prompt; it, its Python and the policy live in Program Files,
  and its registration in HKLM: standard users can't change any of it.
- The session folder is read from the claude process, not from `PWD`; repos are recognised by
  root commit, so renaming the folder or removing the remote doesn't help.
- Managed `env` overrides the shell's, so the session guard can trust `CRG_SESSION_PROFILE`.
- Fail-closed: a broken policy makes Claude Code refuse to start; an unknown folder gets
  `unknown_profile` (the strictest).

## What was verified (Windows 11, Claude Code 2.1.301)

With the package installed through HKLM (as Intune would), in real `claude -p` sessions
(`../tests/e2e/run_coverage.py`), in four test repos with different profiles:

- Per repo: model (`availableModels` exact), `deniedModels`, MCP allowlist **widened** in one
  repo and **narrowed** in another (servers outside it don't even load; claude.ai connectors
  too), `claudeMd`, `language`, `outputStyle`, `permissions.defaultMode`/`deny`/
  `additionalDirectories`, `env` (incl. `DISABLE_TELEMETRY` → analytics off),
  `autoMemoryEnabled`/`autoMemoryDirectory`, `disableBundledSkills`, `disableClaudeAiConnectors`,
  managed hooks, and `requiredMinimumVersion` per repo (Claude Code refuses to start in that repo).
- None of these changed with `--settings`, `.claude/settings.local.json`, `--model`,
  `ANTHROPIC_MODEL`, `--permission-mode bypassPermissions`, spoofed env vars or a renamed copy
  without remote.
- A session started in a low repo couldn't read a high repo, not even with `--add-dir`.
- Standard user: can't write the package, the HKLM value or an HKCU policy key.

[../docs/settings-coverage.md](../docs/settings-coverage.md) classifies all 245 reference keys:
**218 can be set per repo**, 19 can't (11 live in `~/.claude.json`, 7 configure the delivery
itself such as `policyHelper`, 1 is user-only), 7 are deprecated, 1 is unclear; 23 were verified
end to end.

## Findings and limitations

- **Undocumented behaviour this relies on**: Claude Code runs the helper with no arguments and
  with its working directory set to the helper's own folder; the session folder is read from the
  parent `claude.exe` (after an auto-update it is named `claude.exe.old.<ts>.<pid>`). If a future
  version launches the helper differently, sessions get `unknown_profile` (no hole, but everyone
  is strict): re-run the e2e kit on every new Claude Code version before rolling it out.
- **Only the native `claude` / `claude.exe` binary is recognised.** Claude Code installed with npm
  (the process is `node`), or the binary started under another name (a renamed copy, a symlink
  alias such as `cc`), leaves the session folder unknown: the session gets `unknown_profile`, and
  if that profile has `confine_to_repo`, session_guard confines it to the repo of its current
  folder and blocks it outside any repo.
- **The helper output replaces every other managed source** (MDM file, HKLM/plist, HKCU): the
  baseline must live in `../admin/policy/profiles/baseline.json`. **Server-managed settings (claude.ai
  console) win over the helper**: if they exist, the helper doesn't run.
- **Settings are fixed at session start.** Moving to another repo mid-session doesn't change
  them; session_guard blocks the move if that repo is stricter.
- `permissions.defaultMode` is only the starting mode (`--permission-mode acceptEdits` wins), hence
  `allowed_permission_modes` (verified live on Linux, Claude Code 2.1.303: `--permission-mode
  acceptEdits` in a high repo starts in that mode, and session_guard blocks the first prompt).
- A denied `--model` falls back to the account default, not to the profile's `model`: pin a model
  with a one-entry `availableModels` (+ `availableModelsMatch: "exact"`).
- Not observable in `-p` (so not verified): `effortLevel` (hooks receive no `effort`, despite the
  docs), `viewMode` (TUI only), `enableArtifact` (the Artifact tool is absent in `-p` anyway).
- Shell-command path extraction is heuristic (the guard's).
- Also run on Linux (Claude Code 2.1.303, real `claude -p` sessions, managed settings holding only
  `policyHelper`, a shell launcher instead of the `.exe`): the session folder was found and the right
  profile applied in tier repos, per-repo profiles, subfolders, a nested repo and outside any repo,
  and `--model`, `--settings` and spoofed `PWD` / `CRG_*` / `ANTHROPIC_MODEL` didn't change it.
  There is no Linux install layout or script.
- Not tested: macOS (code written: `ps`/`lsof`), VS Code / JetBrains / Desktop app (other process
  trees), `--worktree`, `refreshIntervalMs`, the CI workflow on GitHub
  (`../admin/workflows/policy.yml`).
- Found on the way, and fixed **here only**: a protected repo cloned *inside* another repo is
  reachable by `Grep`/`grep -r` on the outer repo with the guard alone (it scans below folders
  outside repos only). session_guard checks untracked/ignored folders and submodules for that.

## Layout

```
helper.py             the policyHelper: finds the session folder, picks the profile, prints the settings
session_cwd.py        the working folder of the claude process that started the helper (PEB / lsof)
session_guard.py      the hook every profile gets: no moving to a stricter repo, confine_to_repo,
                      allowed_permission_modes
crg-policy-helper.cs  the launcher (Windows requires an .exe for policyHelper.path)
```

It reads the policy files CI builds from `../admin/policy` (`helper\critical-repos.json` and
`policy\repo-settings.json` in the install folder) and reuses the guard's repo matching
(`block_critical_repos.py`, copied next to it on the endpoint).

## Quick start

```powershell
python admin\tools\build.py --check                       # validate the policy
python admin\tools\build.py --explain <url or folder>     # what a repo gets
python tests\test_build.py                                # validator catches the usual mistakes
python tests\test_session_guard.py                        # session guard, simulated events
# elevated, to try it for real on this machine (tests\local-install\README.md):
powershell -ExecutionPolicy Bypass -File tests\local-install\install-test.ps1
powershell -ExecutionPolicy Bypass -File tests\local-install\uninstall-test.ps1
```

Real-session tests: [../tests/e2e/README.md](../tests/e2e/README.md). Coverage of every settings
key: [../docs/settings-coverage.md](../docs/settings-coverage.md).
