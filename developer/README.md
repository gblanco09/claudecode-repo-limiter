# developer: what ends up on an endpoint (example)

What the MDM (Intune, Group Policy, Jamf...) leaves on each developer machine, with the Windows
paths. The developer doesn't install or configure anything; they just start `claude` inside a
repository. Nothing in this folder is edited by hand: it is **generated** from
[`../admin/policy`](../admin/policy) (see [How this folder was generated](#how-this-folder-was-generated)).

This folder only holds the text files that show the layout and the policy. The binaries and the
scripts (`crg-policy-helper.exe`, `python\`, the `.py` files) aren't copied here; the table below
says where each one comes from.

## The install folder (admin-only)

```
C:\Program Files\ClaudeCode\repo-settings\
  crg-policy-helper.exe
  launcher.cfg                                  (example: repo-settings/launcher.cfg)
  python\
  helper\
    helper.py
    session_cwd.py
    session_guard.py
    block_critical_repos.py
    critical-repos.json                         (example: repo-settings/helper/critical-repos.json)
  policy\
    repo-settings.json                          (example: repo-settings/policy/repo-settings.json)

HKLM\SOFTWARE\Policies\ClaudeCode  value "Settings"   (example: managed-settings.json)
  or C:\Program Files\ClaudeCode\managed-settings.json
```

`C:\Program Files` and `HKLM\SOFTWARE\Policies` can only be written by administrators, so a
developer can't change any of it. Also set machine-wide: `git config --system
fetch.writeCommitGraph true` (the guard looks up each repo's first commit on every call; a
commit-graph makes that about 10x faster).

## Where each file comes from in production

There are two kinds of files: the **policy files**, which change whenever the admin changes the
policy, and the **code**, which only changes with a new version of this repo.

| File on the endpoint | Made from | Made by | Changes when |
|---|---|---|---|
| `helper\critical-repos.json` | `admin/policy/critical-repos.txt` and `guard-tiers.json` | The admin repo's CI: `tools/build.py --out` (runs `tools/build_policy.py`). Clones each listed repo's history (no file contents) to read its first commit and stores only salted scrypt hashes of the URLs and commits, next to each tier's rules and the tool sets from `guard-tiers.json` | The admin merges a policy change |
| `policy\repo-settings.json` | `admin/policy/profiles/*.json`, `policy.json`, `repo-profiles.txt` | Same CI step. Validates the profiles, resolves nothing (the helper merges `extends` at run time), hashes the per-repo entries | The admin merges a policy change |
| `managed-settings.json` (the HKLM value or file) | Fixed: `{"policyHelper": {"path": ...}}` | IT, once, in the MDM configuration (Anthropic's ADMX template for the registry value, or a file deployment) | Only if the install path or refresh interval changes |
| `crg-policy-helper.exe` | `helper/crg-policy-helper.cs` | IT, with the .NET Framework compiler that ships with Windows: `csc /target:exe /out:crg-policy-helper.exe helper\crg-policy-helper.cs` | New version of this repo |
| `launcher.cfg` | Fixed: `python\python.exe` and `helper\helper.py` | IT, part of the MDM package | Never |
| `helper\helper.py`, `session_cwd.py`, `session_guard.py` | `helper/` | IT, copied into the MDM package | New version of this repo |
| `helper\block_critical_repos.py` | `guard/` | IT, copied into the MDM package | New version of this repo |
| `python\` | Official Windows embeddable Python 3.12 (python.org) | IT, unzipped into the MDM package | Python updates |

So in practice:

1. **The admin** edits `admin/policy/` and merges a pull request. The admin repo's workflow
   ([`../admin/workflows/policy.yml`](../admin/workflows/policy.yml)) validates it on the pull
   request and, on merge, publishes `critical-repos.json`, `repo-settings.json` and `SHA256SUMS`
   on the `policy-latest` release.
2. **The MDM** takes those two files from the release (it should check them against `SHA256SUMS`) and copies
   `critical-repos.json` to `helper\` and `repo-settings.json` to `policy\` of the install folder.
3. **IT**, once and on each new version of this repo, builds the MDM package with the code (the
   `.exe`, `launcher.cfg`, the four `.py` files, `python\`) and the managed setting.
   [`../tests/local-install/make_package.py`](../tests/local-install/make_package.py) does exactly
   these steps on one machine and can serve as the reference.

The guard applies a new `critical-repos.json` on the next tool call; a new `repo-settings.json`
reaches new sessions at once and open ones at the helper's next refresh (`refreshIntervalMs`,
15 minutes here).

## What a session receives

Claude Code runs the helper before the first prompt. The helper finds the folder the session was
started in, identifies its repository and returns the baseline plus that tier's profile. Those
become the session's managed settings, which the developer can't override. They are never written
to disk on the endpoint; [`session-examples/`](session-examples) shows what they look like per
tier:

| File | Profile | Adds to the baseline |
|---|---|---|
| `settings-unclassified.json` | `baseline` | Nothing: the common base |
| `settings-medium.json` | `medium` | Web tools denied |
| `settings-high.json` | `high` | Web tools denied, plan mode at start, Opus 5.5 only, confined to the repo, only plan / default modes |
| `settings-critical.json` | `high` (via `policy.json`) | Same as `high`; the guard also blocks the first prompt, so no work starts |

To see what a specific repository gets: `python admin/tools/build.py --explain <url or folder>`.

## How this folder was generated

All of it comes from one command, run from the repo root:

```powershell
python -I admin\tools\make_examples.py
```

What [`make_examples.py`](../admin/tools/make_examples.py) does, file by file:

| File here | How |
|---|---|
| `managed-settings.json` | Written from a constant in the script: the `policyHelper` entry with the Windows install path, `timeoutMs` 15000 and `refreshIntervalMs` 900000 |
| `repo-settings/launcher.cfg` | Written from a constant (the same two lines `make_package.py` writes) |
| `repo-settings/helper/critical-repos.json` and `repo-settings/policy/repo-settings.json` | Runs `admin/tools/build.py --out`, the same command CI runs, so they are the real hashed files for the current `admin/policy/` |
| `session-examples/settings-*.json` | Loads the policy, and for each tier calls the helper's own `build_settings()` (the code that runs on the endpoint) with an example session folder (`C:\Users\dev\repos\payments`, `billing`, `docs`, `other-project`), then replaces `${CRG_PYTHON}`, `${CRG_GUARD}` and `${CRG_HOME}` with the Windows install paths, as the installed helper does |

The current files were generated on 2026-10-20 on Windows 11 with Python 3.12.10 and git 2.54,
from `admin/policy/` as it is in this repo (policy ids: `critical-repos.json` e56339a88d4241dd,
`repo-settings.json` 37808eaf0c8d2808). Building the two policy files cloned the history of the
four listed repos with the git credentials of the machine that ran it (TFGTagging is private); in CI the
`POLICY_READ_TOKEN` secret plays that role.

Run it again after any change to `admin/policy/`. Each run picks a fresh random salt, so the two
hashed files always show up as changed in git, even when the policy didn't change. The session
examples only change when the profiles do.

## macOS

Same layout under `/Library/Application Support/ClaudeCode/repo-settings/`, with the helper run
directly by Python (no `.exe`) and the managed setting in a `com.anthropic.claudecode`
configuration profile. Not tested yet.
