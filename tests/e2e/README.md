# e2e kit: real Claude Code sessions against the installed policyHelper

Checks, setting by setting, that sessions opened in different repos get their profile, and that
the usual bypass attempts don't change it. Needs Windows, admin rights (install/uninstall) and a
logged-in `claude`. Each run starts ~15 short `claude -p` sessions (Opus/Sonnet: costs a little).

From the repo root:

```powershell
# 1. fixtures (throwaway repos with fake remotes) + the e2e policy generated from policy-template/
python tests\e2e\setup_fixtures.py C:\temp\rs-e2e

# 2. build the test package WITH the e2e policy and install it (elevated). make_package.py needs
#    tests\local-install\python: if missing, run install-test.ps1 once first (it downloads it).
$env:CRG_POLICY_DIR = "C:\temp\rs-e2e\policy"; python tests\local-install\make_package.py; Remove-Item Env:CRG_POLICY_DIR
powershell -ExecutionPolicy Bypass -File tests\local-install\install-test.ps1

# 3. run (results: C:\temp\rs-e2e\logs\coverage-results.json), optionally refresh the coverage table
$env:CRG_E2E_DIR = "C:\temp\rs-e2e"; python tests\e2e\run_coverage.py
python docs\make_coverage.py

# 4. remove it (elevated), then rebuild the test package with the real policy
powershell -ExecutionPolicy Bypass -File tests\local-install\uninstall-test.ps1
python tests\local-install\make_package.py
```

While the e2e package is installed it applies to **every new session on the machine**: its
baseline allows only the test MCP server `mcp-common` (your own MCP servers and claude.ai
connectors are blocked), sets test `claudeMd` codewords and runs a probe hook from this
user-writable folder. Uninstall when done.

Expected: every check `ok`, except `effortLevel` and `viewMode`, which are reported `info`
(not observable in `-p`). Don't start the runner from inside a Claude Code session without
care: it strips inherited `CLAUDE*` variables, but your own session's hooks still see the
commands.
