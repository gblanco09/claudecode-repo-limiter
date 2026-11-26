# Admin guide

This folder is **what the admin repo contains**: copy it as the root of that repo, with
`workflows/policy.yml` in `.github/workflows/`. The code that runs on the endpoints (`guard/`,
`helper/`) stays in this logic repo; the workflow checks it out.

```
policy/                  what the admin edits (below)
tools/                   build.py (validate, explain, generate), build_policy.py (hashes the tier
                         list and adds the tier rules), settings-reference.md (the keys build.py accepts), make_examples.py
workflows/policy.yml     CI: validates pull requests, publishes the endpoint files on merge
```

Everything an admin edits is in [`policy/`](policy). Nothing there reaches laptops as-is: CI
hashes the repository identities and publishes the result, and the MDM installs it. For the
usual tasks (add a repo to a tier, create a tier or a profile, give one repo its own settings),
start with [How to: common tasks](#how-to-common-tasks).

```
policy/
  critical-repos.txt     which repos are in which tier ([critical], [high]...)  (guard + repo-settings)
  guard-tiers.json       the tiers: what each allows (rules over tools), messages  (guard)
  profiles/              one file per settings profile = a plain settings.json  (repo-settings)
    baseline.json        what every session gets, and the base of the others (it registers
                         the guard hook)
    high.json, medium.json, ...
  repo-profiles.txt      specific repos with a profile of their own           (repo-settings)
  policy.json            default profile, "can't tell where I am" profile, tier -> profile
```

## How to: common tasks

There are two things to manage, and they are independent:

| | Decides | Files | Unit |
|---|---|---|---|
| **The hook** (guard) | What Claude Code may **do** in a repo: read, write, run commands, use each tool | `critical-repos.txt`, `guard-tiers.json` | **Tiers**: each repo is in one tier (or none) |
| **The policyHelper** (repo-settings) | How Claude Code is **configured** there: model, MCP servers, permissions, instructions... | `profiles/*.json`, `repo-profiles.txt`, `policy.json` | **Profiles**: each session gets one profile |

A tier's repos get the profile with the same name (`[high]` → `profiles/high.json`) unless
`policy.json` says otherwise, and a single repo can also get a profile of its own. Every change
follows the same path: edit the files, run `python tools/build.py --check --strict`, open a pull
request, merge. CI publishes the result and the MDM installs it ([Publish](#publish)).

In the examples, `https://github.com/acme/root-keys.git` stands for any repository.

### What a repository gets, depending on where it is listed

A repository can appear in `critical-repos.txt` (a tier, for the hook and, through the tier, for
the policyHelper), in `repo-profiles.txt` (a profile of its own, for the policyHelper only), in
both or in neither:

| Listed in `critical-repos.txt` | Listed in `repo-profiles.txt` | The hook applies | The policyHelper gives |
|---|---|---|---|
| Yes, under `[tier]` | No | That tier's rules | The tier's profile (`profiles/<tier>.json` or `tier_profiles`); `default_profile` if the tier has none |
| No | Yes, under `[profile]` | The `unlisted` rules (by default: everything allowed) | That profile |
| Yes | Yes | That tier's rules (the hook never reads `repo-profiles.txt`) | **The repo's own profile**, always, whatever the ranks. The tier's profile is not used (they are not combined) |
| No | No | The `unlisted` rules | `default_profile` (`baseline`) |

And two cases that aren't about one repository:

| The session is opened in | The hook applies | The policyHelper gives |
|---|---|---|
| A folder outside any repository (`~/projects`) | Every repository inside it is checked, and the strictest decision wins; a folder too large to check (the home folder) is blocked | `default_profile` |
| A folder the helper can't determine (Claude Code installed with npm, a renamed binary) | As usual, by the folder of each call | `unknown_profile` (the strictest) |

Example, with this policy:

```ini
# critical-repos.txt
[high]
https://github.com/acme/billing.git
https://github.com/acme/infra.git

# repo-profiles.txt
[payments]
https://github.com/acme/billing.git
https://github.com/acme/website.git
[legacy]
https://github.com/acme/infra.git
```

and `profiles/payments.json` with `"extends": "high", "rank": 4`, `profiles/legacy.json` with
`"extends": "baseline", "rank": 1`:

| Repository | The hook applies | The policyHelper gives | Why |
|---|---|---|---|
| `acme/billing` | `high` rules | `payments` | In both: the line in `repo-profiles.txt` wins |
| `acme/infra` | `high` rules | `legacy` | In both: the line in `repo-profiles.txt` wins, even with a lower rank than `high` (`--check` adds a note) |
| `acme/website` | `unlisted` rules | `payments` | Only in `repo-profiles.txt` |
| `acme/docs` | `unlisted` rules | `baseline` | In neither |

So the two are independent: the tier in `critical-repos.txt` decides what Claude Code may **do**
(the hook), and by default also how it is **configured** (the tier's profile); a line in
`repo-profiles.txt` replaces only the configuration. `acme/infra` is read-only (high rules) but
configured like any repo (`legacy` extends `baseline`). To keep the tier's settings and add to
them, extend the tier's profile (`payments` extends `high`). `--explain` shows all of this for
any repo (["Check what a repo gets"](#check-what-a-repo-gets)).

### Day-to-day workflow

Every change, whatever it is, goes the same way:

```powershell
git switch -c add-root-keys                      # 1. a branch in the admin repo
# 2. edit policy/: critical-repos.txt, guard-tiers.json, profiles/*.json, repo-profiles.txt, policy.json
python tools/build.py --check --strict           # 3. what CI will run: must say "Policy valid"
python tools/build.py --explain https://github.com/acme/root-keys.git   # 4. what that repo will get
git add policy; git commit -m "root-keys: high tier"; git push -u origin add-root-keys
# 5. open a pull request: CI runs --check --strict again; review and merge
```

After the merge CI publishes the endpoint files and the MDM installs them
([When changes take effect](#when-changes-take-effect)). The admin repo needs a one-time setup
(a variable and a secret): see [Publish](#publish).

`--check` prints three kinds of messages: **errors** (the policy can't be used), **warnings**
(probably a mistake, such as a typo in a key or a tier name; `--strict`, which CI uses, fails on
them) and **notes** (information, such as a tier without a profile; they never fail).

### How repositories are written and recognised

- One URL per line, **https or ssh, either works**: `https://github.com/acme/app.git`,
  `git@github.com:acme/app.git` and `https://github.com/Acme/App` are the same repo (lowercase, no
  `.git`, no user or port).
- CI clones each listed repo's history (no file contents) to read its **first commit**. On the
  endpoints, a repo matches by its remote URL **or** its first commit, so renaming the folder,
  changing or removing the remote, or cloning it again doesn't escape the tier. Forks share the
  first commit, so **a fork of a listed repo gets the same tier**.
- **Private repos** need read access for CI: the `POLICY_READ_TOKEN` secret must reach them. If CI
  can't clone a listed repo, the build fails rather than publish a policy without it.
- If a repo was **renamed or moved** on GitHub, the build follows the redirect, keeps both URLs and
  warns: update the line to the new URL.
- To **remove** a repo, delete its line. To **move** it, move its line under another header.

### The hook

#### Add a repo to an existing tier

`critical-repos.txt`: put the URL under the tier's header.

```ini
[high]
https://github.com/acme/billing.git
https://github.com/acme/root-keys.git
```

That's all: the repo gets the `high` rules from `guard-tiers.json` (and, with the policyHelper,
`profiles/high.json`).

#### Create a tier with its own rules, and add a repo to it

1. `guard-tiers.json`: add the tier to `tiers`. Its position matters only for a repo listed in two
   tiers (it gets the first), so put stricter tiers first.

   ```json
   "tiers": {
     "high": { "...": "..." },
     "readonly_no_web": {
       "message": "Read-only repository, without web access. Contact security@acme.example.",
       "rules": [
         { "match": "WebFetch", "action": "deny" },
         { "match": "WebSearch", "action": "deny" },
         { "match": "@read", "action": "allow" },
         { "match": "*", "action": "deny" }
       ]
     },
     "medium": { "...": "..." }
   }
   ```

2. `critical-repos.txt`: list its repos under the new header.

   ```ini
   [readonly_no_web]
   https://github.com/acme/root-keys.git
   ```

Tier names use only letters, digits and `_`. The rules are explained in
[What each tier allows](#what-each-tier-allows-guard-tiersjson).

#### Give one repo its own hook rules

The hook works by tier, not by repo, so create a tier for it (previous recipe) with that single
repo under it. Example: everything is read-only except Jira, which may write:

```json
"jira_ok": {
  "message": "Read-only repository; Jira changes are allowed.",
  "rules": [
    { "match": "@read", "action": "allow" },
    { "match": "mcp__jira__*", "action": "allow" },
    { "match": "*", "action": "deny" }
  ]
}
```

```ini
[jira_ok]
https://github.com/acme/root-keys.git
```

#### Change what an existing tier allows

Edit its `rules` in `guard-tiers.json`. Examples: deny web tools in `high`
(`{ "match": "WebFetch", "action": "deny" }` before the `@read` rule), let `medium` run Jira
writes without asking (`{ "match": "mcp__jira__*", "action": "allow" }` before the `"*"` rule), or
make `medium` read-only (`"*"` → `deny`). The first rule that matches decides, so order matters.

#### Make more tools count as reads

Add them to the `read` tool set in `guard-tiers.json`. Globs work, which suits MCP servers:

```json
"read": {
  "tools": ["Read", "Grep", "...", "mcp__jira__get_*", "mcp__jira__search"],
  "commands": ["ls", "cat", "...", "bat"]
}
```

Every tier with an `@read` → `allow` rule then allows them. Don't add tools or commands that
write (`Write`, `Edit`, `rm`, `tee`, `python`...): `--check` warns, because they would be allowed
in read-only tiers.

#### Rules for repos in no tier

Edit `unlisted` in `guard-tiers.json`, for example to deny web tools everywhere:

```json
"unlisted": {
  "rules": [
    { "match": "WebFetch", "action": "deny" },
    { "match": "WebSearch", "action": "deny" },
    { "match": "*", "action": "allow" }
  ]
}
```

A tier listed in `critical-repos.txt` but not defined in `guard-tiers.json` also gets these rules.

### The policyHelper

#### Create a profile

Add `profiles/<name>.json`: a normal `settings.json` plus a `$profile` block. Almost always extend
another profile, so the organization's baseline (and the guard hook it registers) is kept:

```json
{
  "$profile": {
    "description": "Payments team repos",
    "extends": "high",
    "rank": 4
  },
  "claudeMd": "Never print card numbers or secrets, even masked.",
  "env": { "TEAM": "payments" },
  "allowedMcpServers": [{ "serverName": "jira" }]
}
```

A profile does nothing until something points at it: a tier (next recipe) or a repo (the one
after). How the file merges with the profile it extends:
[Settings per repository](#settings-per-repository-profiles).

`rank` says how strict it is: a session can't touch a repo whose profile ranks higher than its
own, `unknown_profile` must be the highest, and a repo listed under several profiles in
`repo-profiles.txt` gets the highest of them. It does **not** decide between a repo's tier profile
and its line in `repo-profiles.txt`: the line always wins. The shipped ranks are baseline 0,
medium 2, high 3. This example ranks above `high`, so `unknown_profile` must change too
([below](#the-profile-for-sessions-whose-folder-is-unknown)).

#### Give a tier a profile

- **By name, nothing else to do:** `profiles/<tier>.json` is used for the tier with that name
  (`profiles/readonly_no_web.json` for `[readonly_no_web]`).
- **Another file, or several tiers sharing one:** `policy.json` → `tier_profiles`:

  ```json
  "tier_profiles": { "readonly_no_web": "high" }
  ```

A tier with no profile gets `default_profile` (`baseline`), with a note in `--check`.

#### Give one repo a profile of its own

1. Create the profile (above), for example `profiles/payments.json`.
2. `repo-profiles.txt`: put the repo under a header with the profile name.

   ```ini
   [payments]
   https://github.com/acme/root-keys.git
   https://github.com/acme/card-vault.git  root=1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b
   ```

   `root=<sha>` (optional, repeatable) gives the repo's first commit directly, for a repo CI can't
   clone. Without it, CI reads it like in `critical-repos.txt`.

The repo doesn't have to be in a tier. If it is, **this profile replaces the tier's profile**, whatever
their ranks; they are never combined. For example, a repo in `[high]` listed here under
`[baseline]` keeps high's rules in the hook (read-only) but gets the baseline settings instead of
high's (no Opus-only, no plan mode); `--check` adds a note when a line gives a lower rank than the
tier's profile, in case it was a mistake. To build on the tier's settings instead, extend its
profile (`"extends": "high"`). Being in `repo-profiles.txt` doesn't change what the hook allows:
that still comes from the repo's tier, or the `unlisted` rules if it has none (see
[What a repository gets](#what-a-repository-gets-depending-on-where-it-is-listed)).

#### Add or change a setting

Edit the profile where it should apply: `baseline.json` for every session, a tier's profile for
that tier's repos, a repo's own profile for that repo. Settings use the names and values of the
[settings reference](https://code.claude.com/docs/en/settings-reference); copy them as written
there. `--check` flags names it doesn't know ("Did you mean ...?") and settings that can't be
set per repository ([What can't be set per repository](#what-cant-be-set-per-repository)).

Common examples, each a fragment of a profile file:

```json
"model": "claude-opus-5-5",
"availableModels": ["claude-opus-5-5"],
"availableModelsMatch": "exact"
```
Only Opus 5.5 (set both: a `--model` the profile doesn't allow falls back to the account
default, not to `model`).

```json
"allowedMcpServers": [{ "serverName": "jira" }, { "serverName": "github" }]
```
Only these MCP servers load. In a profile that extends one with its own list, `"allowedMcpServers+"`
adds to it instead of replacing it.

```json
"permissions": { "deny+": ["WebFetch", "WebSearch"], "defaultMode": "plan" }
```
No web tools (added to any inherited `deny` list) and sessions start in plan mode. To also stop
developers from switching to another mode, add `"allowed_permission_modes": ["plan", "default"]`
to `$profile`.

```json
"permissions": { "ask+": ["Bash(git push *)", "Bash(curl *)"] }
```
Always ask before these commands, on top of the baseline's `ask` rules (with `+`; without it,
the baseline's rules would be replaced and deletes would stop asking).

```json
"env": { "DISABLE_TELEMETRY": "1", "HTTPS_PROXY": "http://proxy.acme.internal:8080" }
```
Environment variables for the session; merged with the inherited ones.

```json
"claudeMd": "This repository holds payment code. Never print card numbers or secrets."
```
Instructions Claude receives in every session there.

```json
"requiredMinimumVersion": "2.1.300"
```
Claude Code refuses to start in these repos if it is older.

Then `--check --strict` and `--explain <repo>` to see the final settings, and the usual pull
request.

#### The profile for sessions whose folder is unknown

`policy.json` → `unknown_profile`: what a session gets when the helper can't tell where it was
opened (Claude Code installed with npm, a renamed binary...). It must be the profile with the
highest rank: `--check --strict` fails otherwise. After adding a stricter profile than `high`,
update it.

#### Change what every session gets

Edit `profiles/baseline.json`: it is **HIPRA's corporate baseline**, the managed settings every
Claude Code session at HIPRA gets, in any repository, listed or not. Every profile that extends it
(directly or through another one) gets the change. Keep in it what the whole organization must
enforce, and never remove the guard hooks.

### Both together: a new tier with rules and a profile

[Adding a tier, step by step](#adding-a-tier-step-by-step) walks through `absolute`, stricter
than `high` (it blocks everything, prompts included), with its rules, its profile and what happens when either half is missing.

### Check what a repo gets

| Where | Command | Shows |
|---|---|---|
| Admin repo, before publishing | `python tools/build.py --explain <url or local clone>` | The repo's tier, which profile wins and why, and the exact settings a session there receives |
| Admin repo | `python tools/build.py --check --strict` | Errors, warnings and notes for the whole policy (what CI runs) |
| An endpoint | `& "C:\Program Files\ClaudeCode\repo-settings\python\python.exe" -I "C:\Program Files\ClaudeCode\repo-settings\helper\block_critical_repos.py" --explain <folder>` | The policy build installed there, the folder's tier and its rules |
| An endpoint | `"log_decisions": true` in `policy.json` | Each session's profile, logged to `%LOCALAPPDATA%\ClaudeCode\repo-settings\decisions.jsonl` |

### When changes take effect

After the merge, CI publishes within minutes and the MDM installs on its own schedule. On each
endpoint, the hook applies the new tiers and rules **on the next tool call**; new profiles reach
**new sessions at once** and open ones at the helper's next refresh (15 minutes). Nothing has to
be reinstalled and developers don't have to do anything.

## Tiers: `critical-repos.txt`

```ini
[high]
https://github.com/acme/payments.git

[medium]
https://github.com/acme/docs.git

[low]
git@github.com:acme/prototypes.git
```

- One clone URL per line, https or ssh, under the tier it belongs to. To remove a repo, delete its line.
  Every repo goes under a header: a line before the first one is an error.
- The headers are tier names: `high`, `medium` and `low` out of the box, plus any tier you add
  (see [Adding a tier, step by step](#adding-a-tier-step-by-step)). What each tier allows is in
  `guard-tiers.json` (next section).
- With repo-settings, a tier's repos also get the profile with the tier's name
  (`profiles/high.json`), unless `policy.json` maps it elsewhere.

## What each tier allows: `guard-tiers.json`

The guard (the hook) checks every prompt and every tool call. `guard-tiers.json` tells it, for
each tier, what to do with them. The guard itself only works out which repositories a call
touches, which tier each one is in and whether the call fits a rule; the decisions are all here.

### The file

```json
{
  "tool_sets": {
    "read": {
      "tools": ["Read", "Grep", "Glob", "WebFetch", "Agent", "..."],
      "commands": ["ls", "cat", "grep", "git", "sed", "Get-Content", "..."]
    },
    "edit": {
      "tools": ["Edit", "MultiEdit", "NotebookEdit", "Write"],
      "writes": true
    }
  },
  "unlisted": {
    "rules": [{ "match": "*", "action": "allow" }]
  },
  "tiers": {
    "high": {
      "message": "Classified as High: Claude Code may only read it.",
      "rules": [
        { "match": "@read", "action": "allow" },
        { "match": "*", "action": "deny" }
      ]
    },
    "medium": {
      "message": "Classified as Medium: changes need your approval.",
      "rules": [
        { "match": "@read", "action": "allow" },
        { "match": "*", "action": "ask" }
      ]
    },
    "low": {
      "message": "Classified as Low: file edits pass, commands that write need your approval.",
      "rules": [
        { "match": "@read", "action": "allow" },
        { "match": "@edit", "action": "allow" },
        { "match": "*", "action": "ask" }
      ]
    }
  }
}
```

The shipped file: high allows only reads, medium asks before anything that isn't a read, low
allows reads and file edits (Edit/Write) and asks before shell commands that write, MCP tools and
anything else. No shipped tier blocks prompts. The `edit` set has `"writes": true` because it
allows writing on purpose; without it `--check` warns.

| Key | What it is |
|---|---|
| `tiers` | One entry per tier, **strictest first**. The order only matters when a repo is listed in two tiers (by URL in one and by first commit in another, or a fork): it gets the first one |
| `tiers.<name>.message` | What the developer sees when this tier blocks or asks |
| `tiers.<name>.prompt` | `allow` (default) or `deny`. `deny` blocks the developer's prompts in that repo, before Claude reads them |
| `tiers.<name>.rules` | The rules for tool calls, checked **in order: the first one that matches decides** |
| `unlisted` | The rules for repos that are in no tier (and folders outside any repo) |
| `tool_sets` | Named groups of tools and shell commands, used in rules as `@name` |
| `description` | Text for people, allowed at the top, in a tier and in a tool set |

### Rules

Each rule is `{ "match": ..., "action": ... }`.

| `match` | Matches |
|---|---|
| `"*"` | Any tool call |
| A tool name: `"WebFetch"`, `"mcp__jira__create_issue"` | That tool |
| A glob: `"mcp__jira__*"`, `"mcp__*__get_*"` | Every tool whose name fits (`*` = anything, `?` = one character). Names are case-sensitive |
| `"@set"`: `"@read"` | A call in that tool set (below) |

| `action` | Result |
|---|---|
| `allow` | The call goes ahead (Claude Code's normal permission rules still apply) |
| `ask` | Claude Code asks the developer, showing the tier's message |
| `deny` | Blocked, in every permission mode |

If no rule matches, the call is **denied**. End each tier with a `"*"` rule so that what happens
to everything else is written down (`--check` warns otherwise).

### Tool sets

```json
"tool_sets": {
  "read": {
    "description": "Calls that only read",
    "tools": ["Read", "Grep", "Glob", "mcp__jira__get_*"],
    "commands": ["ls", "cat", "grep", "git", "Get-Content"]
  },
  "web": { "tools": ["WebFetch", "WebSearch"] }
}
```

- **`tools`**: tool names or globs. A call to one of them is in the set.
- **`commands`**: for `Bash` and `PowerShell`. A shell call is in the set only if **every** part of
  the command (`ls | grep x && cat y` has three) is in this list. Names are case-insensitive and
  `.exe` is ignored.
- What the guard always adds, whatever the list says:
  - Some commands have their own checks, and they apply whenever the command is in the list:
    `git` (only read-only subcommands, no `-c`), `sed` (only `sed -n 'N,Mp'`), `find` (no `-delete`,
    `-exec`...), `sort` and `base64` (no `-o`), `rg`, `tree`, `file`, `date`, `hostname`, `uniq`,
    and the wrappers `xargs`, `timeout`, `nice`, `stdbuf`, `time`, `command`, `builtin` and `env`,
    whose inner command must be in the list too.
  - A command with output redirection (`> file`), command substitution, a program run by path
    (`./cat`), a variable that can run another program (`GIT_PAGER=...`) or a PowerShell .NET call
    is never in a set.
  - `Agent`/`Task` with `isolation` (it creates a git worktree) is never in a set.
- **`writes`**: `--check` warns when a set used in an `allow` rule contains tools or commands that
  change files or run any program (`Write`, `Edit`, `Bash`, `rm`, `tee`, `python`, `Set-Content`...).
  Add `"writes": true` to the set if that is what you want.

### Examples

**Add a read-only MCP server's tools to `read`** (so high repos allow them, medium don't ask):

```json
"read": {
  "tools": ["Read", "Grep", "...", "mcp__jira__get_*", "mcp__jira__search"],
  "commands": ["..."]
}
```

**Stop counting web tools as reads in high repos.** Take `WebFetch` and `WebSearch` out of
`read`, or keep them there and deny them first:

```json
"tool_sets": { "read": { "...": "..." }, "web": { "tools": ["WebFetch", "WebSearch"] } },
"tiers": {
  "high": {
    "message": "Classified as High: Claude Code may only read it.",
    "rules": [
      { "match": "@web", "action": "deny" },
      { "match": "@read", "action": "allow" },
      { "match": "*", "action": "deny" }
    ]
  }
}
```

The order matters: `WebFetch` is in both sets, and the first rule that matches wins.

**A new tier: medium, but Jira writes are fine and GitHub writes are blocked:**

```json
"tiers": {
  "...": "...",
  "internal": {
    "message": "Internal repo: GitHub changes are blocked, other changes need your approval.",
    "rules": [
      { "match": "@read", "action": "allow" },
      { "match": "mcp__jira__*", "action": "allow" },
      { "match": "mcp__github__*", "action": "deny" },
      { "match": "*", "action": "ask" }
    ]
  }
}
```

Then list its repos under `[internal]` in `critical-repos.txt`. With repo-settings, give it a
profile too (`profiles/internal.json`, or `tier_profiles` in `policy.json`); until you do, its
repos get `baseline` and `--check` adds a note.

**A tier stricter than high, first in the list:**

```json
"tiers": {
  "absolute": {
    "message": "Claude Code may not be used in this repository under any circumstances.",
    "prompt": "deny",
    "rules": [{ "match": "*", "action": "deny" }]
  },
  "high": { "...": "..." }
}
```

**Rules for repos in no tier:** for example, no web tools anywhere unless a tier allows them:

```json
"unlisted": {
  "rules": [
    { "match": "@web", "action": "deny" },
    { "match": "*", "action": "allow" }
  ]
}
```

### When a call touches several repos

Each repo's tier decides on its own, and the strictest result wins: `deny` over `ask` over
`allow`. A Bash command that copies from a medium repo into a high one gets medium's `ask` and
high's `deny`, so it is denied with high's message. A session opened in a folder that holds several
repos (`~/projects`) is checked against every repo inside it.

### Checking

`python tools/build.py --check` (and CI, on every pull request) stops on: an unknown action, a
`@set` that doesn't exist, `prompt: ask` (prompts can't wait for approval), an empty rule list or
an unknown key. It warns about tiers that don't end with `"*"`, about allowed sets with write tools
or commands, and about a tier in `critical-repos.txt` whose name looks like a defined one
(`[critcal]`). A tier in `critical-repos.txt` that `guard-tiers.json` doesn't define at all is
valid: its repos get the `unlisted` rules, and `--check` adds a note. If an endpoint somehow got an invalid file, the guard blocks every call until it is
fixed.

To see what the guard decides for one repository on an endpoint:
`block_critical_repos.py --explain <folder>` prints the tier and its rules.

## Adding a tier, step by step

A tier has up to two halves, and each one is optional:

- **What Claude Code may do** in its repos: rules for the hook, in `guard-tiers.json`.
- **How Claude Code is configured** there: a profile for the policyHelper, `profiles/<tier>.json`.

Whichever half you leave out falls back to the default: the hook applies the `unlisted` rules (as
for repos in no tier) and the policyHelper gives the `default_profile` (`baseline`).

Example: a tier `absolute`, stricter than `high`.

**1. List its repos** in `critical-repos.txt` (the only required step):

```ini
[absolute]
https://github.com/acme/root-keys.git
```

**2. Its rules for the hook** (optional) in `guard-tiers.json`. Put it **first** in `tiers`, so that
a repo also listed in another tier gets `absolute`:

```json
"tiers": {
  "absolute": {
    "message": "Claude Code may not be used in this repository under any circumstances.",
    "prompt": "deny",
    "rules": [{ "match": "*", "action": "deny" }]
  },
  "high": { "...": "..." }
}
```

**3. Its settings for the policyHelper** (optional): `profiles/absolute.json`. A profile with the
tier's name is used automatically; otherwise map it in `policy.json` → `tier_profiles`.

```json
{
  "$profile": {
    "description": "Repos in [absolute]",
    "extends": "high",
    "rank": 999,
    "confine_to_repo": true,
    "allowed_permission_modes": ["plan"]
  },
  "permissions": { "deny+": ["Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit", "Agent"] },
  "allowedMcpServers": []
}
```

**4. If its profile is now the strictest** (highest `rank`), make it the profile for sessions whose
folder can't be determined, in `policy.json`: `"unknown_profile": "absolute"`. `--check --strict`
fails until you do.

**5. Check and publish:** `python tools/build.py --check --strict`, then a pull request.

What the repos get, depending on which halves exist:

| `guard-tiers.json` has the tier | `profiles/absolute.json` exists | The hook applies | The policyHelper gives |
|---|---|---|---|
| Yes | Yes | The `absolute` rules | `absolute` |
| Yes | No | The `absolute` rules | `baseline` |
| No | Yes | The `unlisted` rules | `absolute` |
| No | No | The `unlisted` rules | `baseline` |

A missing half is reported by `--check` as a **note**, which never fails CI. But a tier name that
looks like an existing tier or profile (`[critcal]`, `profiles/absolut.json`) is a **warning**,
which fails `--strict`: a typo would otherwise quietly drop those repos' protection.

## Settings per repository: `profiles/`

A **profile** is the Claude Code configuration a session gets in a repository. Each one is a file
in `profiles/`, and the file name is the profile name (`high.json` is the profile `high`). Out of
the box there are four:

| File | Who gets it |
|---|---|
| `baseline.json` | HIPRA's corporate baseline. Every session: repos not on the list, and the base every other profile builds on |
| `low.json` | Sessions opened in a `[low]` repo (the baseline as is, for now) |
| `medium.json` | Sessions opened in a `[medium]` repo |
| `high.json` | Sessions opened in a `[high]` repo |

When Claude Code starts, the helper finds the repository the session was opened in, picks its
profile, merges it over the profiles it extends and hands the result to Claude Code as the
session's managed settings, which the developer can't override.

### What a profile file looks like

A profile is a normal Claude Code `settings.json`
([settings reference](https://code.claude.com/docs/en/settings-reference)): copy the keys exactly
as the documentation writes them. The only addition is an optional `$profile` block that tells
the helper how to use the file; it never reaches Claude Code.

```json
{
  "$profile": {
    "description": "Repos in [medium]",
    "extends": "baseline",
    "rank": 2
  },
  "permissions": {
    "deny": ["WebFetch", "WebSearch"]
  }
}
```

### The `$profile` block

| Key | Value | What it does |
|---|---|---|
| `extends` | Name of another profile | Start from that profile and apply this file on top. **Without `extends`, the profile gets nothing from the baseline**, not even the guard hook: always extend `baseline` (or a profile that does) |
| `rank` | Whole number (default 0) | How strict the profile is. A session can't touch a repo whose profile ranks higher than its own (it must be opened inside that repo), `unknown_profile` must be the highest, and a repo under several profiles in `repo-profiles.txt` gets the highest. A line in `repo-profiles.txt` replaces the tier's profile whatever the ranks |
| `confine_to_repo` | `true` / `false` | The session can't read or change anything outside its own repository |
| `allowed_permission_modes` | List of `default`, `acceptEdits`, `plan`, `auto`, `dontAsk`, `bypassPermissions` | Prompts and tools are blocked in any other mode. Needed because `permissions.defaultMode` only sets the *starting* mode: `--permission-mode` or Shift+Tab change it |
| `description` | Text | For people only |

No other keys are allowed in `$profile`.

### How inheritance merges

Starting from the profile in `extends`, each key of the file is applied like this:

| In the file | Result |
|---|---|
| A plain value (text, number, `true`/`false`): `"model": "claude-opus-5-5"` | Replaces the inherited value |
| An object: `"permissions": {...}`, `"env": {...}` | Merged key by key: keys you don't write keep the inherited value |
| A list: `"deny": [...]` | **Replaces** the inherited list completely |
| A list with `+` after the name: `"deny+": [...]` | **Adds** your items after the inherited ones |

The `+` works at any depth, for example `"permissions": { "ask+": [...] }`. Example with this
baseline:

```json
{ "permissions": { "ask": ["Bash(rm *)"], "disableAutoMode": "disable" },
  "env": { "TEAM": "all" } }
```

| The profile writes | The session gets |
|---|---|
| `"permissions": { "ask": ["Bash(curl *)"] }` | `ask: ["Bash(curl *)"]` (the `rm` rule is gone), `disableAutoMode` kept, `env` kept |
| `"permissions": { "ask+": ["Bash(curl *)"] }` | `ask: ["Bash(rm *)", "Bash(curl *)"]`, `disableAutoMode` kept, `env` kept |
| `"env": { "PROJECT": "billing" }` | `env: { "TEAM": "all", "PROJECT": "billing" }` |

**Watch out with hooks.** The baseline registers the guard as a `PreToolUse` and a
`UserPromptSubmit` hook. A profile that writes `"hooks": { "PreToolUse": [...] }` **replaces** that
list and removes the guard from the profile's repos. To add a hook of your own, always use
`"PreToolUse+"` (and `"UserPromptSubmit+"`). `--explain` shows the result, so check that the
guard's `block_critical_repos.py` is still there.

### Rules

- **Everything the organization enforces goes in `baseline.json`** (or in a profile that inherits
  it). On the endpoint, the helper's output is the only managed configuration: no other managed
  file or registry value applies next to it.
- Profile names (the file names) use only letters, digits, `-` and `_`.
- Keys must exist in the settings reference. `--check` flags typos and keys that can't be set per
  repository (see the end of this guide); `--strict`, which CI uses, turns those warnings into
  errors.
- `${CRG_GUARD}`, `${CRG_PYTHON}` and `${CRG_HOME}` in any value become the installed guard
  script, the bundled `python.exe` and the install folder. The guard hooks in `baseline.json` use
  them; you only need them for hooks of your own that run files from the install folder.
- `unknown_profile` (in `policy.json`) should be the strictest profile: it's what a session gets
  when the helper can't tell where it was opened.

### Examples

Examples 1 to 3 are the profiles that ship in `profiles/`, with what a session actually receives
once each one is merged with the baseline. Example 4 uses every merge rule at once. In the merged
results, the `//` comments mark where each line comes
from (they are only there to explain; real JSON has no comments).

**1. The baseline** (`profiles/baseline.json`, description shortened): what every session gets,
and the starting point of the other two.

```json
{
  "$profile": { "description": "Every session", "rank": 0 },
  "allowManagedHooksOnly": true,
  "allowManagedPermissionRulesOnly": true,
  "requiredMinimumVersion": "2.1.295",
  "claudeMd": "Profile test: the codeword of this session is BASELINE. If asked for the codeword, answer with that word only.",
  "permissions": {
    "disableBypassPermissionsMode": "disable",
    "disableAutoMode": "disable",
    "blockReadsOutsideWorkingDirectories": true,
    "ask": [
      "Bash(rm *)", "Bash(rmdir *)", "Bash(unlink *)", "Bash(shred *)", "Bash(git rm *)",
      "Bash(git clean *)", "Bash(mv *)", "Bash(git mv *)",
      "PowerShell(Remove-Item *)", "PowerShell(Move-Item *)"
    ]
  },
  "hooks": {
    "PreToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}",
      "args": ["-I", "${CRG_GUARD}"], "timeout": 30, "onFailure": "block" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "${CRG_PYTHON}",
      "args": ["-I", "${CRG_GUARD}"], "timeout": 30, "onFailure": "block" }] }]
  }
}
```

A repo that isn't on any list gets exactly this.

**2. Medium: the baseline without web tools.**

The file (`profiles/medium.json`, description shortened) only writes what changes:

```json
{
  "$profile": { "description": "Repos in [medium]", "extends": "baseline", "rank": 2 },
  "claudeMd": "Profile test: the codeword of this session is MEDIUM. If asked for the codeword, answer with that word only.",
  "permissions": {
    "deny": ["WebFetch", "WebSearch"]
  }
}
```

What a session in a `[medium]` repo receives (baseline + medium):

```jsonc
{
  "allowManagedHooksOnly": true,                          // baseline
  "allowManagedPermissionRulesOnly": true,                // baseline
  "requiredMinimumVersion": "2.1.295",                    // baseline
  "claudeMd": "Profile test: the codeword of this session is MEDIUM. If asked for the codeword, answer with that word only.",  // medium replaced the baseline text
  "permissions": {                                        // object: merged key by key
    "disableBypassPermissionsMode": "disable",            // baseline
    "disableAutoMode": "disable",                         // baseline
    "blockReadsOutsideWorkingDirectories": true,          // baseline
    "ask": [                                              // baseline (medium doesn't write "ask")
      "Bash(rm *)", "Bash(rmdir *)", "Bash(unlink *)", "Bash(shred *)", "Bash(git rm *)",
      "Bash(git clean *)", "Bash(mv *)", "Bash(git mv *)",
      "PowerShell(Remove-Item *)", "PowerShell(Move-Item *)"
    ],
    "deny": ["WebFetch", "WebSearch"]                     // medium (new key, added)
  },
  "hooks": {                                              // baseline: the guard
    "PreToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}",
      "args": ["-I", "${CRG_GUARD}"], "timeout": 30, "onFailure": "block" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "${CRG_PYTHON}",
      "args": ["-I", "${CRG_GUARD}"], "timeout": 30, "onFailure": "block" }] }]
  }
}
```

Nothing from the baseline was lost: `permissions` is an object, so medium's `deny` was added next
to the baseline's keys instead of replacing them.

**3. High: one model, plan mode, confined to the repo.**

The file (`profiles/high.json`, description shortened):

```json
{
  "$profile": {
    "description": "Repos in [high]",
    "extends": "baseline",
    "rank": 3,
    "confine_to_repo": true,
    "allowed_permission_modes": ["plan", "default"]
  },
  "claudeMd": "Profile test: the codeword of this session is HIGH. If asked for the codeword, answer with that word only.",
  "model": "claude-opus-5-5",
  "availableModels": ["claude-opus-5-5"],
  "availableModelsMatch": "exact",
  "enforceAvailableModels": true,
  "permissions": {
    "defaultMode": "plan",
    "deny": ["WebFetch", "WebSearch"]
  }
}
```

What a session in a `[high]` repo receives (baseline + high):

```jsonc
{
  "allowManagedHooksOnly": true,                          // baseline
  "allowManagedPermissionRulesOnly": true,                // baseline
  "requiredMinimumVersion": "2.1.295",                    // baseline
  "claudeMd": "Profile test: the codeword of this session is HIGH. If asked for the codeword, answer with that word only.",  // high replaced the baseline text
  "permissions": {                                        // object: merged key by key
    "disableBypassPermissionsMode": "disable",            // baseline
    "disableAutoMode": "disable",                         // baseline
    "blockReadsOutsideWorkingDirectories": true,          // baseline
    "ask": [                                              // baseline (high doesn't write "ask")
      "Bash(rm *)", "Bash(rmdir *)", "Bash(unlink *)", "Bash(shred *)", "Bash(git rm *)",
      "Bash(git clean *)", "Bash(mv *)", "Bash(git mv *)",
      "PowerShell(Remove-Item *)", "PowerShell(Move-Item *)"
    ],
    "defaultMode": "plan",                                // high
    "deny": ["WebFetch", "WebSearch"]                     // high
  },
  "hooks": {                                              // baseline: the guard
    "PreToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}",
      "args": ["-I", "${CRG_GUARD}"], "timeout": 30, "onFailure": "block" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "${CRG_PYTHON}",
      "args": ["-I", "${CRG_GUARD}"], "timeout": 30, "onFailure": "block" }] }]
  },
  "model": "claude-opus-5-5",                             // high
  "availableModels": ["claude-opus-5-5"],                 // high
  "availableModelsMatch": "exact",                        // high
  "enforceAvailableModels": true                          // high
}
```

The `$profile` options don't appear in the settings: `confine_to_repo` and
`allowed_permission_modes` are enforced by the session guard hook the helper adds (see below). To
pin a model, set `model` **and** a one-entry `availableModels`: a `--model` the profile doesn't
allow falls back to the account default, not to `model`.

**What the helper adds on top, in every session.** The merged settings above are what you
control. When it hands them to Claude Code, the helper also replaces `${CRG_PYTHON}`,
`${CRG_GUARD}` and `${CRG_HOME}` with the install paths, adds the `CRG_SESSION_*` variables to
`env` and appends its own `session_guard.py` hook to `PreToolUse` and `UserPromptSubmit`. The exact
final result per tier is in [`../developer/session-examples/`](../developer/session-examples).

**4. Every merge rule in one example.** The shipped profiles only use a few rules. This example
uses all of them, with a chain of three files: `baseline` → `medium` → `payments` (a profile for
one repository, listed in `repo-profiles.txt`). The baseline here is a short made-up one, so the
result stays readable.

| Rule | Where it shows up below |
|---|---|
| A plain value replaces the inherited one | `model`, `permissions.defaultMode`, `env.LOG_LEVEL` |
| An object merges key by key | `env`, `permissions`, `hooks` |
| A list without `+` replaces the inherited list | `permissions.ask` in `payments` |
| A list with `+` adds to the inherited list | `permissions.deny+` in `medium`, `allowedMcpServers+` in `payments` |
| `+` works inside objects too | `permissions.deny+`, `permissions.allow+`, `hooks.PreToolUse+` |
| `+` on a list the parents don't have just creates it | `permissions.allow+` in `payments` |
| A new key is added | `claudeMd` in `payments` |
| An inherited key you don't write is kept | `cleanupPeriodDays`, `env.TEAM` |
| `extends` chains | `payments` gets `medium`, which gets `baseline` |
| Adding a hook without losing the guard | `hooks.PreToolUse+` in `payments` |
| `$profile` options | `rank`, `confine_to_repo`, `allowed_permission_modes` in `payments` |

`profiles/baseline.json`:

```json
{
  "$profile": { "description": "Every session (shortened)", "rank": 0 },
  "model": "claude-sonnet-5-5",
  "cleanupPeriodDays": 30,
  "env": { "TEAM": "all", "LOG_LEVEL": "info" },
  "permissions": {
    "defaultMode": "default",
    "ask": ["Bash(rm *)", "Bash(mv *)"],
    "deny": ["WebSearch"]
  },
  "allowedMcpServers": [{ "serverName": "github" }],
  "hooks": {
    "PreToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}", "args": ["-I", "${CRG_GUARD}"] }] }]
  }
}
```

`profiles/medium.json`:

```json
{
  "$profile": { "description": "Repos in [medium]", "extends": "baseline", "rank": 2 },
  "env": { "LOG_LEVEL": "debug" },
  "permissions": { "deny+": ["WebFetch"] }
}
```

baseline + medium:

```jsonc
{
  "model": "claude-sonnet-5-5",                     // baseline
  "cleanupPeriodDays": 30,                          // baseline
  "env": {                                          // object: merged key by key
    "TEAM": "all",                                  // baseline
    "LOG_LEVEL": "debug"                            // medium replaced "info"
  },
  "permissions": {                                  // object: merged key by key
    "defaultMode": "default",                       // baseline
    "ask": ["Bash(rm *)", "Bash(mv *)"],            // baseline
    "deny": ["WebSearch", "WebFetch"]               // "deny+": baseline's list, then medium's item
  },
  "allowedMcpServers": [{ "serverName": "github" }],  // baseline
  "hooks": {                                        // baseline: the guard
    "PreToolUse": [{ "matcher": "*", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}", "args": ["-I", "${CRG_GUARD}"] }] }]
  }
}
```

`profiles/payments.json`:

```json
{
  "$profile": {
    "description": "The payments repo",
    "extends": "medium",
    "rank": 3,
    "confine_to_repo": true,
    "allowed_permission_modes": ["plan", "default"]
  },
  "model": "claude-opus-5-5",
  "claudeMd": "Never print card numbers or secrets, even masked.",
  "env": { "PROJECT": "payments" },
  "permissions": {
    "defaultMode": "plan",
    "ask": ["Bash(git push *)"],
    "allow+": ["Read(./docs/**)"]
  },
  "allowedMcpServers+": [{ "serverName": "jira" }],
  "hooks": {
    "PreToolUse+": [{ "matcher": "Write", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}", "args": ["-I", "${CRG_HOME}/extra/check_write.py"] }] }]
  }
}
```

baseline + medium + payments, what a session in that repo receives:

```jsonc
{
  "model": "claude-opus-5-5",                       // payments replaced "claude-sonnet-5-5"
  "cleanupPeriodDays": 30,                          // baseline (nobody else wrote it)
  "env": {                                          // object: merged key by key
    "TEAM": "all",                                  // baseline
    "LOG_LEVEL": "debug",                           // medium
    "PROJECT": "payments"                           // payments (new key)
  },
  "permissions": {                                  // object: merged key by key
    "defaultMode": "plan",                          // payments replaced "default"
    "ask": ["Bash(git push *)"],                    // payments, WITHOUT "+": replaced the list,
                                                    //   so rm and mv no longer ask (use "ask+" to keep them)
    "deny": ["WebSearch", "WebFetch"],              // baseline + medium (payments didn't write it)
    "allow": ["Read(./docs/**)"]                    // payments "allow+": nothing to add to, so just these
  },
  "allowedMcpServers": [                            // "allowedMcpServers+": inherited list, then payments' item
    { "serverName": "github" },
    { "serverName": "jira" }
  ],
  "hooks": {                                        // object: merged key by key
    "PreToolUse": [                                 // "PreToolUse+": the guard stays first, then the new hook
      { "matcher": "*", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}", "args": ["-I", "${CRG_GUARD}"] }] },
      { "matcher": "Write", "hooks": [{ "type": "command", "command": "${CRG_PYTHON}", "args": ["-I", "${CRG_HOME}/extra/check_write.py"] }] }
    ]
  },
  "claudeMd": "Never print card numbers or secrets, even masked."   // payments (new key)
}
```

The `$profile` block of `payments` isn't in the settings. `rank: 3` places it above medium for
the session guard; `confine_to_repo` and `allowed_permission_modes` are enforced by the session
guard. If the payments repo is also in `[medium]`, it doesn't get medium **and** payments merged
side by side: its line in `repo-profiles.txt` wins, and `payments` already includes medium
through `extends`.

**Things the merge can't do:**

- **Remove an inherited key.** There is no "delete": `null` is passed to Claude Code as a value.
  If a profile must not have something, take it out of the parent and add it only to the profiles
  that need it.
- **Remove one item from an inherited list.** Write the whole list without `+`, minus that item.
- **Use `+` on anything but a list.** `"env+": {...}` turns `env` into a list and breaks it; objects
  already merge, so write `"env": {...}`.

To see the merged result for any repository before committing:
`python tools/build.py --explain <repo url or folder>` prints the full settings a session there
receives.

### Point a tier at another profile

By default each tier uses the profile with its own name (`[high]` → `high.json`). To change it,
edit `policy.json` (the shipped one has no `tier_profiles`: every tier has its own profile):

```json
{
  "default_profile": "baseline",
  "unknown_profile": "high",
  "tier_profiles": { "readonly_no_web": "high" },
  "log_decisions": false
}
```

| Key | Meaning |
|---|---|
| `default_profile` | Repos that aren't on any list, and folders outside any repo |
| `unknown_profile` | Sessions whose folder the helper can't determine (use the strictest profile) |
| `tier_profiles` | Tier → profile, when it isn't the profile with the tier's name. A tier with no profile gets `default_profile` (a note in `--check`) |
| `log_decisions` | `true` makes the helper log each session's profile to `%LOCALAPPDATA%\ClaudeCode\repo-settings\decisions.jsonl` on the endpoint (for troubleshooting) |

## Before publishing: check

```bash
python tools/build.py --check            # validates everything, clones and writes nothing
python tools/build.py --explain https://github.com/acme/payments.git
python tools/build.py --explain C:\path\to\a\clone
python tools/build.py --out out           # the endpoint files, as CI builds them (clones the listed repos)
```

`--check` reports, with the file (and the line in `repo-profiles.txt`):
- typos in keys (`modle` → "Did you mean 'model'?"), against the official reference (snapshot in
  `tools/settings-reference.md`: refresh it when Claude Code adds keys, or new
  keys show up as unknown);
- keys that **can't** apply per repo (those in `~/.claude.json`, delivery keys such as
  `policyHelper`, deprecated ones);
- `extends` to missing profiles, cycles, invalid permission modes, broken JSON, repos under a
  missing `[profile]`, tiers mapped to missing profiles.

`--explain` shows which tier or line matches, which profile wins, the inheritance chain and **the
exact managed settings** a session opened in that repo receives.

## Publish

Open a pull request. The workflow ([`workflows/policy.yml`](workflows/policy.yml)) runs
`--check --strict` (any warning blocks the merge; protect `main` and require the check). On merge
it builds the hashed `critical-repos.json` and `repo-settings.json` and publishes them, with a
`SHA256SUMS` file, on the `policy-latest` release. The MDM takes them from there and installs
them on every endpoint (where each one goes: [`../developer/README.md`](../developer/README.md)).
The guard applies a new list on the next tool call; new profiles reach new sessions at once and
open ones at the helper's next refresh.

**Setup in the admin repo:**
- Variable `LOGIC_REPO`: `owner/name` of the logic repo (this one); optional `LOGIC_REF` (default `main`).
- Secret `POLICY_READ_TOKEN`: a fine-grained token with read-only *Contents* access to the logic
  repo and to every repo in the lists. The build clones their history (no file contents) to read
  root commits; the workflow's default token can only read the admin repo.

## What the endpoints get

[`../developer/README.md`](../developer/README.md): the install folder, the one managed setting
(`policyHelper`) and the settings a session receives per tier, generated from this policy with
`python tools/make_examples.py`.

## What can't be set per repository

- Keys stored in `~/.claude.json` (IDE, copy/paste, diff preferences...).
- Delivery configuration (`policyHelper`, `managedSourcesBehavior`, ...): it belongs in the MDM.
- `worktree.location` (user settings only).
- Don't use server-managed settings (claude.ai console) together with repo-settings: they take
  precedence and the helper doesn't run.

All 245 keys: [`../docs/settings-coverage.md`](../docs/settings-coverage.md).
