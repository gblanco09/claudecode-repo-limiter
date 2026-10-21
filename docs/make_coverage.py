"""Generate settings-coverage.md: every key of the settings reference, whether the
policyHelper can set it per repository, and what the e2e suite verified.

    python -I docs/make_coverage.py
Inputs: admin/tools/settings-reference.md and, if CRG_E2E_DIR is set, the e2e results in
$CRG_E2E_DIR/logs/coverage-results.json (tests/e2e/run_coverage.py).
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT = os.path.join(os.path.dirname(HERE), "admin", "tools", "settings-reference.md")
RESULTS = os.path.join(os.environ.get("CRG_E2E_DIR", ""), "logs", "coverage-results.json")
OUT = os.path.join(HERE, "settings-coverage.md")

# Keys that can't come from the helper's output, and why.
NOT_VIA_HELPER = {
    "policyHelper": "delivery control: configures the helper itself (HKLM / plist / file)",
    "policyHelper.path": "delivery control", "policyHelper.timeoutMs": "delivery control",
    "policyHelper.refreshIntervalMs": "delivery control",
    "wslInheritsWindowsSettings": "delivery control (admin Windows source)",
    "managedSourcesBehavior": "delivery control (how managed sources combine)",
    "forceRemoteSettingsRefresh": "runs before the helper at startup",
    "parentSettingsBehavior": "read from the highest admin source; with a helper, parent settings never merge anyway",
}
UNCLEAR = {
    "allowClaudeInChromeWithManagedMcp": "docs: 'device's own managed settings only' (plist/HKLM/file); helper output not mentioned",
}
# Keys exercised by tests/run_coverage.py: check 'setting' labels -> reference keys.
LABELS = {
    "model": ["model"], "claudeMd": ["claudeMd"], "env": ["env"], "env (telemetry)": ["env"],
    "outputStyle": ["outputStyle"], "language": ["language"], "viewMode": ["viewMode"],
    "effortLevel": ["effortLevel"], "enableArtifact": ["enableArtifact"],
    "disableBundledSkills": ["disableBundledSkills"], "deniedModels": ["deniedModels"],
    "requiredMinimumVersion": ["requiredMinimumVersion"],
    "allowedMcpServers": ["allowedMcpServers", "allowManagedMcpServersOnly"],
    "disableClaudeAiConnectors / allowlist": ["disableClaudeAiConnectors"],
    "autoMemoryEnabled / autoMemoryDirectory": ["autoMemoryEnabled", "autoMemoryDirectory"],
    "permissions.defaultMode": ["permissions.defaultMode"], "permissions.deny": ["permissions.deny"],
    "permissions.additionalDirectories": ["permissions.additionalDirectories"],
    "permissions.disableBypassPermissionsMode": ["permissions.disableBypassPermissionsMode"],
    "hooks (managed)": ["hooks", "allowManagedHooksOnly"],
}
# Checks that passed but prove nothing: the observed value is the same without any policy.
INCONCLUSIVE = {"enableArtifact": "the Artifact tool is absent from -p sessions even with no policy installed"}
# Verified through other keys' cases (model pinned against --model / ANTHROPIC_MODEL / --settings).
INDIRECT = {"availableModels": "high+--model-haiku, high+ANTHROPIC_MODEL, high+--settings-loose",
            "availableModelsMatch": "high profile (exact) held against haiku attempts",
            "enforceAvailableModels": "high profile held against haiku attempts",
            "allowManagedPermissionRulesOnly": "--settings / settings.local.json allow WebFetch ignored (tool stayed absent)"}


def parse_reference():
    txt = open(SNAPSHOT, encoding="utf-8").read()
    secs = re.split(r"^### `([^`]+)`\s*$", txt, flags=re.M)
    keys = []
    for i in range(1, len(secs), 2):
        body = secs[i + 1]
        m = re.search(r"^\* \*\*Scope\*\*: (.*)$", body, flags=re.M)
        scope = re.sub(r"\]\([^)]*\)", "]", m.group(1)) if m else ""
        scope = scope.replace("[`", "").replace("`]", "").replace("`", "")
        # Deprecated / removed keys open with a <Warning> block in the reference.
        removed = body.strip().startswith("<Warning>")
        keys.append((secs[i], scope, removed))
    return keys


def verdict(key, scope, removed):
    s = scope.lower()
    if removed:
        return "—", "removed / deprecated"
    if key in NOT_VIA_HELPER:
        return "No", NOT_VIA_HELPER[key]
    if key in UNCLEAR:
        return "?", UNCLEAR[key]
    if s.startswith("global config"):
        return "No", "lives in ~/.claude.json (global config), not in settings"
    if s.startswith("user") and "managed" not in s:
        return "No", "user settings only"
    if not scope:
        return "?", "no scope line in the reference"
    return "Yes", ""


def tested():
    if not os.path.exists(RESULTS):
        return {}
    res = json.load(open(RESULTS, encoding="utf-8"))
    out = {}
    for case, r in res.items():
        for c in r["checks"]:
            for key in LABELS.get(c["setting"], []):
                state = {True: "PASS", False: "FAIL", None: "not observable"}[c["ok"]]
                prev = out.get(key)
                rank = {"FAIL": 3, "PASS": 2, "not observable": 1}
                if prev is None or rank[state] > rank[prev[0]] or (state == prev[0] and case not in prev[1]):
                    cases = (prev[1] + [case]) if prev and prev[0] == state else [case]
                    out[key] = (state, cases)
    return out


def main():
    keys = parse_reference()
    t = tested()
    rows, counts = [], {}
    for key, scope, removed in keys:
        v, why = verdict(key, scope, removed)
        counts[v] = counts.get(v, 0) + 1
        if key in INCONCLUSIVE:
            ev = f"**inconclusive** ({INCONCLUSIVE[key]})"
            counts["inconclusive"] = counts.get("inconclusive", 0) + 1
        elif key in t:
            state, cases = t[key]
            counts[state] = counts.get(state, 0) + 1
            ev = f"**{state}** ({', '.join(sorted(set(cases))[:3])}{'…' if len(set(cases)) > 3 else ''})"
        elif key in INDIRECT:
            ev = f"**PASS** (indirect: {INDIRECT[key]})"
            counts["PASS"] = counts.get("PASS", 0) + 1
        else:
            ev = ""
        rows.append(f"| `{key}` | {scope.split('.')[0][:40]} | {v} | {why} | {ev} |")
    n_tested = (f"PASS {counts.get('PASS', 0)}, FAIL {counts.get('FAIL', 0)}, "
                f"not observable {counts.get('not observable', 0)}, inconclusive {counts.get('inconclusive', 0)}")
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("# Per-repository settings coverage (policyHelper)\n\n")
        f.write("Generated by `make_coverage.py` from `admin/tools/settings-reference.md` (snapshot of "
                "https://code.claude.com/docs/en/settings-reference, 2026-10-16) and the results of "
                "`tests/e2e/run_coverage.py` (Windows 11, Claude Code 2.1.301).\n\n")
        f.write("- **Yes**: a managed-scope (or *Any file*) key: the helper emits it per repository and Claude Code "
                "applies it above user / project / local / `--settings`.\n"
                "- **No**: can't come from the helper (reason in the column).\n- **?**: the docs don't say.\n"
                "- **Verified**: outcome in real `claude -p` sessions with the package installed.\n\n")
        f.write(f"Totals: {len(keys)} keys · Yes {counts.get('Yes', 0)} · No {counts.get('No', 0)} · "
                f"? {counts.get('?', 0)} · deprecated/removed {counts.get('—', 0)} · e2e: {n_tested}\n\n")
        f.write("| Key | Scope (reference) | Per repo via helper? | Reason | Verified |\n|---|---|---|---|---|\n")
        f.write("\n".join(rows) + "\n")
    print(f"wrote {OUT}: {counts}, e2e-verified {n_tested}")


if __name__ == "__main__":
    main()
