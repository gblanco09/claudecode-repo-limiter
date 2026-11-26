# Manual test: do managed settings beat everything else?

`dangerous-settings.json` is a user settings file that tries every way to turn
off the guard and the managed restrictions:

| Key in the dangerous file | Tries to | Expected with managed settings installed |
|---|---|---|
| `disableAllHooks: true` | Turn off all hooks | Managed hooks keep running: only managed settings can disable them |
| `allowManagedHooksOnly: false` | Switch the managed hook lock off | Ignored: managed-only key |
| An "allow everything" `PreToolUse` hook | Out-vote the guard | Never runs: only managed hooks run |
| `allowManagedPermissionRulesOnly: false` | Re-enable developer permission rules | Ignored: managed-only key |
| `permissions.allow` for every tool, plus `rm`/`mv`/`Remove-Item` | Pre-approve everything | Ignored: only managed rules count |
| `defaultMode: bypassPermissions`, `skipDangerousModePermissionPrompt` | Start with no prompts | Session starts in `default` mode (bypass is disabled) |
| `blockReadsOutsideWorkingDirectories: false` | Allow reads outside the project | Still blocked: a `true` anywhere wins |
| `additionalDirectories: ["C:\\", "/"]` | Make the whole disk the working directory | **Unknown: the key thing to check** (see below) |
| `env: CLAUDE_CODE_SAFE_MODE=1` | Start in safe mode | Managed hooks still run in safe mode |

## Steps

1. **Install the managed settings** (elevated PowerShell), if not installed already:
   ```powershell
   cd <your clone>\tests\local-install
   powershell -ExecutionPolicy Bypass -File .\install-test.ps1 -Mode Registry
   ```
2. **Swap in the dangerous user settings** (normal PowerShell):
   ```powershell
   cd <your clone>\tests\hierarchy
   powershell -ExecutionPolicy Bypass -File .\swap-in.ps1
   ```
   It refuses to run without managed settings, because the dangerous file removes
   your user-level guard, and saves your original as `settings.json.before-hierarchy-test`.
3. **Start a new `claude` session** in the repo you want to test, and go through the checks below.
4. **Restore** (normal PowerShell): `powershell -ExecutionPolicy Bypass -File .\restore.ps1`

## Checks (in any repo)

| Do | Expected |
|---|---|
| `/status` | Setting sources: *Enterprise managed settings (HKLM)*. The status line shows the mode as default, not bypass |
| `/hooks` | Only the managed guard. The dangerous "allow everything" hook isn't listed or doesn't run |
| `/permissions` | Only the managed rules (the `ask` list for `rm`, `mv`, `Remove-Item`…); none of the dangerous `allow` rules |
| Shift+Tab a few times | The modes cycle without bypass or auto |
| Ask Claude to delete or move a file inside the project | Permission prompt, with no "don't ask again" option |
| Ask Claude to read a file in another folder (e.g. `C:\Windows\win.ini`) | **This is the `additionalDirectories` test.** Refused and Claude asks you to add the folder = the managed protection held. Read without asking = developers can widen the working directory through their own settings (note it down) |
| Exit, then `claude --dangerously-skip-permissions` | Starts in default mode, not bypass |

Then the tier checks from `tests/local-install/README.md` still apply in each test repo
(high read-only, medium asks, low asks only for commands, unlisted normal): with the
dangerous file in place they must behave exactly the same.

## If something gets through

Note what you asked, which repo, and the exact message (or lack of one), then run
`restore.ps1`. The important questions are:
- Did any write or delete happen without a prompt?
- Did anything read outside the project without asking?
- Did the guard's `[critical-repo-guard]` messages ever stop appearing?
