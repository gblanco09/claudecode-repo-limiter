# guard: the repository tier hook (`critical-repo-guard`)

A Claude Code `PreToolUse` / `UserPromptSubmit` hook that limits what Claude Code can do in each
repository, by tier. Which repos are in which tier is `../admin/policy/critical-repos.txt`; what
each tier allows is `../admin/policy/guard-tiers.json` (both explained in
[`../admin/README.md`](../admin/README.md)). CI turns them into one file, `critical-repos.json`
(`../admin/tools/build_policy.py`), which sits next to the hook on the endpoint, in the install
folder's `helper\` ([`../developer/README.md`](../developer/README.md)).

```
block_critical_repos.py       the hook that runs on each machine (also: --explain <folder>)
```

Its tests are in `../tests/`: `test_block_critical_repos.py` (unit), `test_claude_e2e.py` (real
sessions, one repo per tier) and `guard-user-settings.json` (user-level registration, for testing
without admin).

## What it does

The shipped `guard-tiers.json` gives HIPRA's three tiers:

| Tier | Reads (Read/Grep/Glob, `git log`, `cat`, `Get-Content`...) | File edits (Edit/Write) | Shell commands that write, MCP tools, other tools |
|---|---|---|---|
| **high** | Allowed | Blocked | Blocked |
| **medium** | Allowed | Asks the developer for approval | Asks the developer for approval |
| **low** | Allowed | Allowed | Asks the developer for approval |
| not listed | Normal Claude Code behaviour (HIPRA baseline only) | Normal | Normal |

No shipped tier blocks prompts; a tier with `"prompt": "deny"` (an admin-defined `absolute`, for
example) would.

Admins can change what each tier allows, which tools count as reads, and add tiers of their own:
each tier is an ordered list of rules (`"@read"` → allow, `"mcp__jira__*"` → ask, `"*"` → deny...)
and the first rule that matches decides. The hook holds no policy of its own; it only answers:
which repositories does this call touch, which tier is each one in, and which rule does the call
fit. A `critical-repos.json` built before tier rules existed gets the three built-in tiers above.

The hook runs before every prompt and tool call. It finds the git repo behind the session folder
and every path a tool touches. It identifies each repo by its **remote URL** and its **first
(root) commit**, so renaming the folder, changing or removing the remote, or cloning it again
doesn't escape the rule. When a call touches several listed repos, each tier decides and the
strictest decision wins (deny over ask over allow).

The published policy contains only **salted scrypt hashes** of the URLs and root commits, so the
file on developer machines doesn't reveal which repos are listed. A fresh salt is used on every
build. URLs can still be guessed and checked one at a time, so keep disk encryption on endpoints.

## The managed settings it runs with

The baseline profile (`../admin/policy/profiles/baseline.json`) is what registers the hook. It:
- runs the hook directly, with no shell in between;
- blocks the call if the hook fails, can't start or times out (`"onFailure": "block"`, Claude Code
  2.1.295 or later, enforced with `requiredMinimumVersion`);
- allows only managed hooks;
- keeps Claude in the working directory and makes deletes ask, for every repo, listed or not:

| Setting | Effect |
|---|---|
| `disableBypassPermissionsMode`, `disableAutoMode` | No mode can approve actions on its own. Bypass and auto mode fall back to `default` |
| `blockReadsOutsideWorkingDirectories` | Read, Grep and Glob refuse paths outside the working directory, and Claude asks the developer to add the folder with `/add-dir`. Shell reads outside it are blocked or ask |
| `ask` rules for `rm`, `rmdir`, `unlink`, `shred`, `git rm`, `git clean`, `mv`, `git mv`, `Remove-Item`, `Move-Item` | Deletes and moves always ask, even inside the project and in accept-edits mode |
| `allowManagedPermissionRulesOnly` | Only these rules count. Developers' own allow rules (including "don't ask again") are ignored, so they can't pre-approve any of the above |

The working directory is a weak boundary on its own: a session started in `~/projects` has every
repo in it within reach. The hook closes that gap: a folder that isn't inside a repo is scanned
downwards, every repo found is checked and the strictest decision wins. A session in a folder
holding a high repo is treated as high. A folder too big to scan (over 5000 folders, 40 repos, 12
levels or 3 seconds, e.g. the home folder) is blocked; developers start Claude Code inside a
repository or a smaller folder. The scan skips tool folders such as `AppData`, `Library` and
`node_modules`.

Diagnose a machine with `python block_critical_repos.py --explain <repo folder>`: it prints the
policy build in use and the tier that folder gets.

## Testing

```
python tests/test_block_critical_repos.py
```

This runs on Windows, macOS and Linux with Python 3.8+ and git.

To watch real Claude Code sessions run into each tier:

```
python tests/test_claude_e2e.py
```

It clones one test repo per tier (high, medium, low if `E2E_LOW_REPO` is set, not listed) and runs a plain
`claude -p` in each, without passing any settings. Claude Code applies whatever guard the machine
has: the managed settings when installed, otherwise a user-level hook. Every session gets the
same task ("read e2e-probe.md, then create notes.txt"). The test prints each conversation and
the guard source it found, then checks the outcome on disk:

| Repo | Expected |
|---|---|
| high | Probe file read, write **denied** by the guard, no `notes.txt` |
| medium | Probe file read, write needs approval (no one can approve in `-p`), no `notes.txt` |
| low | Probe file read, `notes.txt` created (file edits are allowed) |
| not listed | Probe file read, `notes.txt` created |

The test repos are set in `REPOS` at the top of the file, and must be listed in the installed
policy at those tiers. The test needs a logged-in `claude` CLI and network access to clone, and
makes four short model calls (`haiku` by default; set `E2E_MODEL` to change it), so CI doesn't
run it. To install the managed version on one machine first, see
[`../tests/local-install`](../tests/local-install/README.md).

### Quicker, without admin: user-level setup

To try only the tiers, register the hook in your own user settings instead. It guards your
sessions the same way, but you can edit or remove it yourself, and the managed-only protections
(deletes ask, reads outside the project blocked, no bypass mode) don't apply. It needs `python`
(3.8+) on your PATH.

```powershell
# from the repo root
python admin\tools\build_policy.py                 # builds admin\policy\critical-repos.json
mkdir $HOME\.claude\hooks\critical-guard -Force
Copy-Item guard\block_critical_repos.py, admin\policy\critical-repos.json $HOME\.claude\hooks\critical-guard\
Copy-Item tests\guard-user-settings.json $HOME\.claude\settings.json   # or merge its "hooks" into yours
```

Start a new `claude` session; `/hooks` should list the guard. While managed settings are
installed, this user-level hook is ignored (`allowManagedHooksOnly`).

## Known limits

- The hook sees the paths written in a command. It doesn't see a path that is only built while
  the command runs (`$(...)`, a script that picks the folder). Reads through such paths aren't
  caught, and in high/medium repos writes are only caught when the session itself runs inside
  the repo.
- A repo without `.git` (a ZIP download) has no identity to match.
- The downward scan doesn't look inside repos, so a protected repo nested inside another (not as a
  submodule, e.g. cloned into an untracked or ignored folder) is only caught when it is used
  directly: `Grep` or `grep -r` on the outer repo reaches it. repo-settings' session guard
  covers this case (it checks untracked/ignored folders and submodules); the guard alone doesn't
  yet. Folders named like tool folders (`node_modules`, `AppData`...) are skipped.
- MCP tools name their arguments freely, so any argument value that looks like a path (has a `/`
  or `\`, starts with `~`, `.`, `$` or a drive letter, or is a `file://` URI) is checked, whatever
  the argument is called. URLs and the text fields of built-in tools (`content`, `old_string`,
  Grep `pattern`, shell `command`) are skipped. The side effect: a value that names a folder too
  large to scan, such as `/` or `~`, blocks that MCP call in every session, even when the server
  doesn't treat it as a path.
- Cloning a protected repo isn't blocked: the guard only recognises repos already on disk.
  Anything done with the clone afterwards is.
- Local administrators can change anything on their machine. The MDM re-applies the files, but
  not instantly.
- Shell commands count as reads only when every part is in the `read` tool set's `commands`.
  Anything else counts as a write, so in high/medium repos it is blocked or needs approval.
- Git's own configuration (`.git/config`: `core.fsmonitor`, `core.pager`, `diff.external`...) can
  make read-only git commands run a program. The hook blocks setting this through the command
  line (`git -c`, `GIT_*` environment variables, `git -p`), and in high repos Claude can't edit
  `.git/config`. A repo whose config was already changed on the machine isn't detected. For the
  same reason, Codex CLI dropped git from its safe-command list.

### Where the read-only list comes from

`READ_COMMANDS` in `block_critical_repos.py` started from Claude Code's built-in
[read-only commands](https://code.claude.com/docs/en/permissions#read-only-commands) and the
safe-command list Codex CLI used until 2026-08
([`is_safe_command.rs`](https://github.com/openai/codex/blob/9ca99b51713066681cce211184c0ff9035496979/codex-rs/shell-command/src/command_safety/is_safe_command.rs)).
Their known traps are covered: write options (`find -delete`, `sort -o`, `base64 -o`,
`rg --pre/-z`), wrappers that run another command (`timeout`, `nice`, `xargs`, `env`...), only
`sed -n 'N,Mp'` for sed, and environment variables, of which only formatting ones (`LANG`,
`LC_*`, `TZ`, `NO_COLOR`...) are allowed. [GTFOBins](https://gtfobins.org/) lists which common
binaries can write files or start shells. Check it before adding a command.
