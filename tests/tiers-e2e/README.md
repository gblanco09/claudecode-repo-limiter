# tiers-e2e: new tiers, new profiles and their fallbacks

Checks that adding tiers (to the hook) and profiles (to the policyHelper) works end to end,
including the fallbacks when one half is missing. It builds a **test policy**: `admin/policy`
plus these additions, with a `claudeMd` codeword in every profile so a live session tells which
profile it got.

| Case | Repo | Tier | Hook rules | Profile | Hook on Edit | Prompt | Profile it gets |
|---|---|---|---|---|---|---|---|
| absolute | `Desktop\test-repos\RiemannSumC` | `absolute` (new, first) | yes: everything denied | `absolute.json` (rank 999) | deny | deny | absolute |
| critical | `Desktop\test-repos\TFGTagging` | `critical` | shipped | via `tier_profiles` | deny | deny | high |
| high | `Desktop\test-repos\AirUPM` | `high` | shipped | `high.json` | deny | allow | high |
| reviewonly | `Desktop\test-repos\GestorPlanesSociales` | `reviewonly` (new) | yes: reads only | `reviewonly.json` | deny | allow | reviewonly |
| per-repo | `~\repos\Small3DRenderer` | none | `unlisted` | `team3d.json` via `repo-profiles.txt` | allow | allow | team3d |
| rulesonly | fixture | `rulesonly` (new) | yes: changes ask | none | ask | allow | baseline |
| profileonly | fixture | `profileonly` (new) | none: `unlisted` | `profileonly.json` | allow | allow | profileonly |
| neither | fixture | `neither` (new) | none: `unlisted` | none | allow | allow | baseline |
| unlisted | fixture | none | `unlisted` | none | allow | allow | baseline |
| override | fixture | `high` | shipped | `baseline` via `repo-profiles.txt` (lower rank than high) | deny | allow | baseline |

Missing repos are skipped. The fixtures are throwaway repos made in `<dir>\repos`.

```powershell
# 1. Fixtures + test policy (anywhere outside this repo)
python tests\tiers-e2e\tiers_kit.py setup C:\Users\<you>\Desktop\tiers-e2e-run

# 2. No admin, no Claude Code: the real hook and helper on the built test policy
python tests\tiers-e2e\tiers_kit.py check C:\Users\<you>\Desktop\tiers-e2e-run

# 3. Live: build the package from the test policy, install it (elevated), run real sessions
$env:CRG_POLICY_DIR = "C:\Users\<you>\Desktop\tiers-e2e-run\policy"; python tests\local-install\make_package.py; Remove-Item Env:CRG_POLICY_DIR
powershell -ExecutionPolicy Bypass -File tests\local-install\install-test.ps1          # elevated
python tests\tiers-e2e\tiers_kit.py live C:\Users\<you>\Desktop\tiers-e2e-run          # normal terminal

# 4. Afterwards (elevated): remove it, then rebuild the package with the real policy
powershell -ExecutionPolicy Bypass -File tests\local-install\uninstall-test.ps1
python tests\local-install\make_package.py
```

`check` asks the helper about each folder directly (it can't play a Claude Code process), and
feeds the hook simulated Edit, Read and prompt events. `live` starts `claude -p` in each folder:
it asks for the codeword (or expects the prompt to be blocked) and, in the fixture repos, asks
Claude to create a file in accept-edits mode (created where the hook allows it, not created where
it asks, since `-p` can't approve). While the test package is installed it applies to every new
Claude Code session on the machine.
