# tests

| Path | What | Needs |
|---|---|---|
| `test_block_critical_repos.py` | Guard unit tests | Python 3.8+, git |
| `test_build.py` | The admin tool (`admin/tools/build.py --check`) catches the usual policy mistakes | Python, git |
| `test_session_guard.py` | Session guard, simulated hook events on throwaway repos | Python, git |
| `test_claude_e2e.py` | Real `claude -p` sessions, one repo per tier, against whatever guard the machine has | Logged-in `claude`, network |
| `e2e/` | Per-repo settings, setting by setting, against the installed policyHelper ([README](e2e/README.md)) | Windows, admin, logged-in `claude` |
| `hierarchy/` | Hostile user settings vs. managed settings, by hand ([README](hierarchy/README.md)) | The test install |
| `local-install/` | Plays the MDM on one Windows machine to try the policyHelper ([README](local-install/README.md)) | Windows, admin |
| `guard-user-settings.json` | Registers the guard at user level, for trying the tiers without admin ([guard README](../guard/README.md#quicker-without-admin-user-level-setup)) | Python on PATH |

The first three run anywhere, without Claude Code:

```powershell
python tests\test_block_critical_repos.py
python tests\test_build.py
python tests\test_session_guard.py
```
