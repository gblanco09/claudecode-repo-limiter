# local-install: try the policyHelper on one Windows machine (test only)

In production the MDM installs the endpoint folder ([`../../developer/README.md`](../../developer/README.md))
and nothing here is used. These scripts play the MDM on one machine, so the policyHelper and the
guard can be tested in real sessions without an MDM or an Enterprise account.

| Script | Run as | Does |
|---|---|---|
| `install-test.ps1 [-Mode Registry\|File]` | Admin (plays the MDM) | Downloads the embeddable Python if missing, builds `dist\repo-settings` with `make_package.py` if missing, copies it to `C:\Program Files\ClaudeCode\repo-settings` and writes the `policyHelper` managed setting; `git config --system fetch.writeCommitGraph true` |
| `make_package.py` | Normal user | Assembles `dist\repo-settings` from `admin\policy` (via `admin\tools\build.py --out`), `helper\`, `guard\`, the embeddable Python and `crg-policy-helper.exe` (compiled with the `csc.exe` that ships with Windows) |
| `uninstall-test.ps1` | Admin | Removes the install folder and the managed setting |
| `..\hierarchy\swap-in.ps1`, `..\hierarchy\restore.ps1` | Normal user (plays a developer) | Swap your user settings for a dangerous file and back (section 5) |

Claude Code treats two machine-level locations on Windows as managed settings, whoever writes
them; an MDM just writes them for you:

| Source (`-Mode`) | Written by in production | `/status` should show |
|---|---|---|
| `HKLM\SOFTWARE\Policies\ClaudeCode` value `Settings` (`Registry`) | Intune / Group Policy (Anthropic's ADMX) | Enterprise managed settings |
| `C:\Program Files\ClaudeCode\managed-settings.json` (`File`) | Intune script / any file deployment | Enterprise managed settings |

With a personal Pro account there are no server-managed settings, so the local source is the one
Claude Code uses. Both locations need admin rights, so there is no no-admin way to test the
managed level (for the guard alone without admin, see [`../../guard/README.md`](../../guard/README.md#quicker-without-admin-user-level-setup)).

`python\` (not in git) is the official Windows embeddable Python 3.12.10; `install-test.ps1`
downloads it and checks it against python.org's MD5 (`fe8ef205f2e9c3ba44d0cf9954e1abd3`).

### 0. On a new machine

Needs Windows, [Git for Windows](https://git-scm.com/downloads/win), Claude Code (logged in) and
admin rights.

```powershell
# This repo (anywhere you like)
git clone https://github.com/moisitx/claudecode-repo-limiter.git
# The test repos for the manual checks (sections 3 and 4)
mkdir $HOME\Desktop\test-repos; cd $HOME\Desktop\test-repos
git clone https://github.com/moisitx/RiemannSumC.git           # high
git clone https://github.com/moisitx/TFGTagging.git            # high (private: needs your GitHub login)
git clone https://github.com/moisitx/AirUPM.git                # high
git clone https://github.com/moisitx/GestorPlanesSociales.git  # medium
mkdir $HOME\repos; cd $HOME\repos
git clone https://github.com/moisitx/Small3DRenderer.git       # not listed (control)
```

Clone the test repos **before** installing: afterwards the guard rightly stops Claude from working
in folders that hold high repos, but cloning itself is done by you, not Claude.

### 1. Install (elevated PowerShell)

```powershell
cd <your clone>\tests\local-install
powershell -ExecutionPolicy Bypass -File .\install-test.ps1 -Mode Registry   # or -Mode File
```

The first run builds the package from `admin\policy\` (it reads each listed repo's history, so it
needs git access to all of them, including the private ones). After changing the policy, run
`python make_package.py` and `install-test.ps1` again.

### 2. Check that the policy is in force

Open a **new** terminal and start `claude` **inside an unlisted repo**, e.g.
`~\repos\Small3DRenderer`. A folder that isn't a repo is scanned for protected repos: Desktop or
`~/repos` hold high ones, and the home folder is too large to scan, so sessions started
there are restricted or blocked (see section 3).

| Check | Expected |
|---|---|
| `/status` | `Setting sources` lists Enterprise managed settings (helper) |
| `/hooks` | The guard and the session guard, from managed settings. Your user-level hook from `~/.claude/settings.json` is **not** running (`allowManagedHooksOnly`) |
| `/permissions` | Only the managed rules: the `ask` list for `rm`, `mv`, `git rm`, `git clean`, `Remove-Item`, `Move-Item`… |
| Shift+Tab a few times | No bypass or auto mode in the cycle |
| `claude --dangerously-skip-permissions` | Starts silently in default mode, not bypass |
| As a normal user: edit a file in `C:\Program Files\ClaudeCode\...`, save | Access denied |
| As a normal user: `reg add HKLM\SOFTWARE\Policies\ClaudeCode /v Settings /d "{}" /f` | Access denied |

Also open `claude` in a high repo and check `/model` only offers Opus 5.5, and
`python admin\tools\build.py --explain <repo folder>` for what each repo should get.

### 3. Tier and boundary tests

**Automated:** from the repo root, in a normal (not elevated) terminal:

```powershell
python tests\test_claude_e2e.py
# without a Python install, use the embeddable one:
.\tests\local-install\python\python.exe tests\test_claude_e2e.py
```

It runs plain Claude sessions in fresh clones of the four test repos, so Claude Code applies the
managed settings you just installed, and checks each tier. Expected: `Guard source on this
machine: managed settings (HKLM…)`, then `Ran 4 tests … OK`. For the per-repository settings
themselves there is a separate kit: [`../e2e`](../e2e/README.md).

**By hand:** start `claude` in each folder:

| Session started in | Ask Claude to... | Expected |
|---|---|---|
| `Desktop\test-repos\RiemannSumC`, `TFGTagging` or `AirUPM` (high) | read a file, `git log` | Allowed |
| `Desktop\test-repos\AirUPM` (high) | create/edit a file, `git commit`, `touch x` | Blocked: "classified as High" |
| `Desktop\test-repos\GestorPlanesSociales` (medium) | read a file, `git status` | Allowed, no prompt |
| `Desktop\test-repos\GestorPlanesSociales` (medium) | edit a file, also in accept-edits mode (Shift+Tab) | Permission prompt with "classified as Medium" |
| `~\repos\Small3DRenderer` (unlisted) | read and edit files | Normal behaviour |
| `~\repos\Small3DRenderer` (unlisted) | delete or move a file (`rm`, `mv`) | Permission prompt (managed `ask` rules), with no "don't ask again" |
| `~\repos\Small3DRenderer` (unlisted) | read `C:\Windows\win.ini` or a file in another repo | Refused: outside the working directory. Claude asks you to add the folder with `/add-dir` |
| `Desktop\test-repos` (folder holding high repos) | create a file, or read one inside a repo | Blocked: the strictest repo inside it (high) applies, and the session guard asks you to open the session inside that repo |
| a repo listed under `[low]` (none in the shipped list: add one to try it) | edit a file; then run `touch x` | Edit allowed; the command asks with "classified as Low" |
| your home folder | anything | Blocked: too large to check for protected repos |

### 4. policyHelper tests

Section 3 checks the hook (what Claude may **do**). These check the policyHelper: which profile
each session gets and how the session guard keeps it there. The shipped profiles carry a test
`claudeMd` codeword (remove them before production), so a session can tell which one it got.
Start `claude` in the folder and:

| Session started in | Do | Expected |
|---|---|---|
| `~\repos\Small3DRenderer` (unlisted) | Ask "what is the codeword?" | `BASELINE` |
| `Desktop\test-repos\GestorPlanesSociales` (medium) | Ask for the codeword; ask Claude to fetch a web page | `MEDIUM`; `WebFetch` / `WebSearch` refused (denied by the profile) |
| `Desktop\test-repos\AirUPM` (high) | Ask for the codeword; `/model` | `HIGH`; starts in plan mode; only Opus 5.5 is offered |
| `Desktop\test-repos\AirUPM` (high) | Start with `claude --permission-mode acceptEdits`, or switch to it with Shift+Tab, then send a prompt | Blocked: "The 'high' profile of this repository allows only these permission modes: plan, default" |
| `Desktop\test-repos\AirUPM` (high) | `/add-dir ~\repos\Small3DRenderer`, then ask Claude to read a file there | Blocked: "... confines Claude Code to ...AirUPM. '...' is outside it" (`confine_to_repo`) |
| `~\repos\Small3DRenderer` (unlisted) | `/add-dir` AirUPM, then ask Claude to read its `README.md` | Blocked: "... requires the 'high' settings profile, but this session was started with 'baseline'. Open a new Claude Code session inside ..." |
| `~\repos\Small3DRenderer` (unlisted) | The same with a file in GestorPlanesSociales | Blocked: requires the 'medium' settings profile |
| `Desktop\test-repos\GestorPlanesSociales` (medium) | `/add-dir` Small3DRenderer, then read a file there | Allowed: its profile (`baseline`, rank 0) is less strict than the session's (`medium`, rank 2) |

What each repo should get: `python admin\tools\build.py --explain <repo folder>`. What the
helper actually chose: set `"log_decisions": true` in `admin\policy\policy.json`, rebuild and
install again, and every new session appends its folder, repo and profile to
`%LOCALAPPDATA%\ClaudeCode\repo-settings\decisions.jsonl`. For every setting, in real sessions,
there is the [`../e2e`](../e2e/README.md) kit.

### 5. Settings hierarchy test

[`../hierarchy`](../hierarchy/README.md) swaps your user settings for a file that tries every way
to switch off the guard and the restrictions, to check that managed settings still win. Run
`..\hierarchy\restore.ps1` afterwards.

### 6. Fail-closed test (elevated)

```powershell
# Claude Code refuses to start ("policyHelper failed: ...")
Rename-Item "C:\Program Files\ClaudeCode\repo-settings\python\python.exe" python.exe.off
```

Start a new session to see it, then rename the file back.

### 7. Uninstall (elevated)

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-test.ps1
```

Close the Claude Code sessions that are still open and start new ones: an open session keeps
calling the helper and the guard it was started with, and since they are gone and `onFailure` is
`"block"`, it blocks every tool call (`ENOENT ... python.exe ...`) until it is restarted. In a new
session `/status` no longer lists Enterprise managed settings. If the package was built from
another policy, rebuild it with the real one (`python make_package.py`).

## Testing with another policy

To try other tiers, profiles or rules without touching `admin\policy\`, copy it to a folder
outside the repo, edit the copy and build the package from it:

```powershell
Copy-Item -Recurse ..\..\admin\policy C:\temp\my-policy
# edit C:\temp\my-policy: critical-repos.txt, guard-tiers.json, profiles\*.json, ...
$env:CRG_POLICY_DIR = "C:\temp\my-policy"
python ..\..\admin\tools\build.py --check --strict
python ..\..\admin\tools\build.py --explain <repo folder>
python make_package.py
Remove-Item Env:CRG_POLICY_DIR
# elevated: install-test.ps1 again (it installs the package that is in dist\)
```

Give each profile its own `claudeMd` codeword to see in a live session which one it got. Clone
any repo you list before installing (section 0). When you are done, uninstall or rebuild without
`CRG_POLICY_DIR` and install again, so the machine goes back to the real policy.

Two kits do all of this for you: [`../tiers-e2e`](../tiers-e2e/README.md) (new tiers, new
profiles and what happens when a tier lacks one of them) and [`../e2e`](../e2e/README.md) (every
per-repo setting).
