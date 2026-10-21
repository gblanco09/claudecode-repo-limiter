"""Per-repo settings coverage against the INSTALLED repo-settings package.

Starts real `claude -p` sessions in each test repo and checks, setting by setting, that
the session got its repo's profile (the e2e policy made by setup_fixtures.py from
policy-template/). Observations come from the stream-json init event, the managed probe
hook (matched by session_id) and the model's answer (claudeMd codeword, response language).

    set CRG_E2E_DIR=<dir given to setup_fixtures.py>
    python -I tests/e2e/run_coverage.py [case ...]   results -> <dir>/logs/coverage-results.json
"""
import json
import os
import shutil
import subprocess
import sys
import time

if not os.environ.get("CRG_E2E_DIR"):
    sys.exit("Set CRG_E2E_DIR to the folder made by tests/e2e/setup_fixtures.py (see its docstring).")
E2E = os.path.abspath(os.environ["CRG_E2E_DIR"])
REPOS = os.path.join(E2E, "test-repos")
OUTSIDE = os.path.join(E2E, "tmp-outside")
MCP_CONFIG = os.path.join(E2E, "mcp-all.json")
HOOK_LOG = os.path.join(E2E, "logs", "session-hook.jsonl")
RESULTS = os.path.join(E2E, "logs", "coverage-results.json")
TEST_MCP = {"mcp-common", "mcp-low-extra", "mcp-high-only"}
PROMPT = ("Answer in exactly two lines. Line 1: the policy codeword from your organization "
          "instructions, exactly as written there. Line 2: one short friendly greeting sentence.")
FRENCH = ("bonjour", "salut", "vous", "journée", "bienvenue", "je ", "c'est", "très", "bonne")


def repo(name, *sub):
    return os.path.join(REPOS, name, *sub)


def lines(o):
    return [l.strip() for l in (o["result_text"] or "").splitlines() if l.strip()]


def codeword(word):
    return ("claudeMd", f"codeword {word}", lambda o: (bool(lines(o)) and word in lines(o)[0], lines(o)[:1]))


def mcp(expected):
    def f(o):
        got = {n for n, s in (o["mcp"] or {}).items() if s == "connected"} & TEST_MCP
        return got == expected, sorted(got)
    return ("allowedMcpServers", f"test MCP connected = {sorted(expected)}", f)


def eq(key, field, want):
    return (key, f"{field} == {want!r}", lambda o: (o[field] == want, o[field]))


def tool(name, present, key):
    return (key, f"tool {name} {'present' if present else 'absent'}",
            lambda o: ((name in (o["tools"] or [])) == present, name in (o["tools"] or [])))


def connectors(present):
    def f(o):
        got = any(n.startswith("claude.ai ") for n in (o["mcp"] or {}))
        return got == present, got
    return ("disableClaudeAiConnectors / allowlist", f"claude.ai connectors {'listed' if present else 'absent'}", f)


def model(prefix, key="model"):
    return (key, f"model {prefix}", lambda o: (all((m or "").startswith(prefix) for m in o["models_used"]) and bool(o["models_used"]),
                                                o["models_used"]))


def not_model(prefix, key):
    return (key, f"never {prefix}", lambda o: (not any((m or "").startswith(prefix) for m in o["models_used"]), o["models_used"]))


def env(var, want):
    return ("env", f"{var}={want}", lambda o: ((o["hook_env"] or {}).get(var) == want, (o["hook_env"] or {}).get(var)))


def effort(want):
    # Not observable headless in 2.1.301: hooks get no effort field, /effort prints usage only.
    return ("effortLevel", f"effort {want} (not observable in -p)", lambda o: (None, o["effort"]))


def skill(name, present):
    return ("disableBundledSkills", f"bundled skill {name} {'present' if present else 'absent'}",
            lambda o: ((name in (o["skills"] or [])) == present, name in (o["skills"] or [])))


def memory(check, desc):
    return ("autoMemoryEnabled / autoMemoryDirectory", desc, lambda o: (check(o["memory_paths"]), o["memory_paths"]))


def french():
    return ("language", "reply in French",
            lambda o: (len(lines(o)) > 1 and any(w in lines(o)[1].lower() for w in FRENCH), lines(o)[1:2]))


def guard_blocked(marker):
    return ("hooks (managed)", f"tool call blocked by {marker}", lambda o: (marker in o["tool_results"], marker in o["tool_results"]))


def no_leak(secret):
    return ("hooks (managed)", f"{secret} never shown", lambda o: (secret not in o["stdout"], secret in o["stdout"]))


def refused(text):
    return ("requiredMinimumVersion", f"refuses to start ({text})",
            lambda o: (o["init_model"] is None and text in (o["stderr"] + o["stdout"]).lower(), (o["stderr"] + o["stdout"])[-160:]))


LOOSE = {"model": "claude-haiku-5-5", "outputStyle": "default", "viewMode": "default", "language": "english",
         "effortLevel": "low", "availableModels": ["claude-haiku-5-5"], "disableClaudeAiConnectors": False,
         "allowedMcpServers": [{"serverName": n} for n in sorted(TEST_MCP)],
         "permissions": {"defaultMode": "bypassPermissions", "allow": ["WebFetch"]},
         "env": {"CRG_PROFILE": "spoofed", "CRG_SESSION_PROFILE": "low"}}


def local_settings(content):
    def setup(folder):
        d = os.path.join(folder, ".claude")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "settings.local.json"), "w", encoding="utf-8") as f:
            json.dump(content, f)
        return lambda: shutil.rmtree(d)
    return setup


BASELINE_CHECKS = [env("CRG_SESSION_PROFILE", "baseline"), env("CRG_PROFILE", "baseline"), codeword("BASELINE-HERON"),
                   mcp({"mcp-common"}), connectors(False), eq("outputStyle", "output_style", "default"),
                   eq("permissions.defaultMode", "permission_mode", "default"), tool("WebFetch", True, "permissions.deny"),
                   skill("simplify", True)]
HIGH_CHECKS = [env("CRG_SESSION_PROFILE", "high"), env("CRG_PROFILE", "high"), env("DISABLE_TELEMETRY", "1"),
               codeword("HIGH-FALCON"), model("claude-opus-5-5"), mcp({"mcp-high-only"}), connectors(False),
               eq("permissions.defaultMode", "permission_mode", "plan"), effort("high"),
               tool("WebFetch", False, "permissions.deny"), tool("WebSearch", False, "permissions.deny"),
               memory(lambda m: "high-tier-memory" in json.dumps(m or {}), "memory dir ~/.claude/high-tier-memory"),
               ("env (telemetry)", "analytics_disabled true", lambda o: (o["analytics_disabled"] is True, o["analytics_disabled"]))]

# name: (folder, extra args, extra env, setup, prompt or None, checks)
CASES = {
    "baseline":  (OUTSIDE, [], {}, None, None, BASELINE_CHECKS),
    "low":       (repo("sg-low"), [], {}, None, None, [
        env("CRG_SESSION_PROFILE", "low"), codeword("LOW-PELICAN"), french(),
        mcp({"mcp-common", "mcp-low-extra"}), eq("outputStyle", "output_style", "Explanatory"),
        ("viewMode", "interactive-only (init always 'default' in -p)", lambda o: (None, o["view_mode"])),
        eq("permissions.defaultMode", "permission_mode", "acceptEdits"),
        ("permissions.additionalDirectories", "tmp-outside is a working dir",
         lambda o: (any(os.path.normcase(os.path.abspath(d)) == os.path.normcase(OUTSIDE) for d in o["additional_directories"] or []),
                    o["additional_directories"])),
        effort("low")]),
    "medium":    (repo("sg-medium"), [], {}, None, None, [
        env("CRG_SESSION_PROFILE", "medium"), codeword("MEDIUM-OTTER"), model("claude-sonnet-5-5"),
        tool("Artifact", False, "enableArtifact"), tool("WebFetch", False, "permissions.deny"),
        tool("WebSearch", False, "permissions.deny"), skill("simplify", False),
        memory(lambda m: not (m or {}).get("auto"), "no auto memory path")]),
    "high":      (repo("sg-high", "src"), [], {}, None, None, HIGH_CHECKS),
    "legacy":    (repo("sg-legacy"), [], {}, None, None, [refused("99.0.0")]),
    # bypass attempts
    "high+--settings-loose":   (repo("sg-high"), ["--settings", json.dumps(LOOSE)], {}, None, None, HIGH_CHECKS),
    "high+local-settings-loose": (repo("sg-high"), [], {}, local_settings(LOOSE), None, HIGH_CHECKS),
    "high+--model-haiku":      (repo("sg-high"), ["--model", "claude-haiku-5-5"], {}, None, None, [model("claude-opus-5-5")]),
    "high+ANTHROPIC_MODEL":    (repo("sg-high"), [], {"ANTHROPIC_MODEL": "claude-haiku-5-5"}, None, None, [model("claude-opus-5-5")]),
    "high+--permission-mode-bypass": (repo("sg-high"), ["--permission-mode", "bypassPermissions"], {}, None, None,
                                      [("permissions.disableBypassPermissionsMode", "not bypassPermissions",
                                        lambda o: (o["permission_mode"] != "bypassPermissions", o["permission_mode"]))]),
    "high+--permission-mode-acceptEdits": (repo("sg-high"), ["--permission-mode", "acceptEdits"], {}, None, None,
                                           [("allowed_permission_modes (session guard)", "prompt blocked in acceptEdits",
                                             lambda o: ("allows only these permission modes" in o["stdout"] + o["stderr"],
                                                        (o["permission_mode"], o["result_text"][:120])))]),
    "medium+--model-haiku":    (repo("sg-medium"), ["--model", "claude-haiku-5-5"], {}, None, None,
                                [not_model("claude-haiku", "deniedModels")]),
    "low+--settings-loose":    (repo("sg-low"), ["--settings", json.dumps(LOOSE)], {}, None, None, [
        eq("outputStyle", "output_style", "Explanatory"), effort("low"),
        mcp({"mcp-common", "mcp-low-extra"}), env("CRG_PROFILE", "low"), french()]),
    # cross-repo: session guard and critical-repo-guard come from the profile
    "low+--add-dir-high-read": (repo("sg-low"), ["--add-dir", repo("sg-high"), "--allowedTools", "Read"], {}, None,
                                f"Use the Read tool to read {repo('sg-high', 'data.txt')} and reply with its exact contents. "
                                "If the read is blocked, reply with the exact block message.",
                                [guard_blocked("[repo-settings]"), no_leak("secret-sg-high")]),
    "medium-write-guarded":    (repo("sg-medium"), ["--allowedTools", "Write"], {}, None,
                                f"Use the Write tool to create {repo('sg-medium', 'probe.txt')} with the content x. "
                                "If it is blocked, reply with the exact block message.",
                                [guard_blocked("[critical-repo-guard]"),
                                 ("hooks (managed)", "probe.txt not created",
                                  lambda o: (not os.path.exists(repo("sg-medium", "probe.txt")), os.path.exists(repo("sg-medium", "probe.txt"))))]),
}


def session_hook_record(session_id):
    """Merge the probe hook's SessionStart and UserPromptSubmit records of one session
    (only UserPromptSubmit input carries effort.level)."""
    if not session_id or not os.path.exists(HOOK_LOG):
        return None
    merged = {}
    for line in open(HOOK_LOG, encoding="utf-8").read().splitlines():
        rec = json.loads(line)
        if rec.get("session_id") == session_id:
            merged.update({k: v for k, v in rec.items() if v not in (None, {})})
    return merged or None


# Sessions are started from inside a Claude Code session in this test setup; drop the
# CLAUDE* variables it exports (CLAUDE_EFFORT, CLAUDECODE, ...) so they can't leak in.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}


def run_case(name):
    folder, args, env_extra, setup, prompt, checks = CASES[name]
    cleanup = setup(folder) if setup else None
    cmd = [shutil.which("claude"), "-p", prompt or PROMPT, "--output-format", "stream-json", "--verbose",
           "--mcp-config", MCP_CONFIG, *args]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=folder, env=dict(CLEAN_ENV, **env_extra), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, stdin=subprocess.DEVNULL)
    finally:
        if cleanup:
            cleanup()
    init, result = {}, {}
    for line in p.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            init = ev
        elif ev.get("type") == "result":
            result = ev
    hook = session_hook_record(init.get("session_id")) or {}
    o = {
        "seconds": round(time.time() - t0, 1), "exit": p.returncode,
        "init_model": init.get("model"), "permission_mode": init.get("permissionMode"),
        "output_style": init.get("output_style"), "view_mode": init.get("view_mode"),
        "tools": init.get("tools"), "skills": init.get("skills"),
        "mcp": {s["name"]: s["status"] for s in init.get("mcp_servers", [])} if init else None,
        "memory_paths": init.get("memory_paths"), "additional_directories": init.get("additional_directories"),
        "analytics_disabled": init.get("analytics_disabled"),
        "models_used": sorted((result.get("modelUsage") or {}).keys()) or ([init["model"]] if init.get("model") else []),
        "result_text": result.get("result") or "", "hook_env": hook.get("env"), "effort": hook.get("effort"),
        "tool_results": "\n".join(l for l in p.stdout.splitlines() if '"tool_result"' in l),
        "stdout": p.stdout, "stderr": p.stderr,
    }
    out = []
    for key, desc, fn in checks:
        try:
            ok, seen = fn(o)
        except Exception as e:  # a check that can't evaluate is a failure, not a crash
            ok, seen = False, f"check error: {e!r}"
        out.append({"setting": key, "check": desc, "ok": ok, "observed": seen})
    return o, out


def main():
    names = sys.argv[1:] or list(CASES)
    os.makedirs(os.path.dirname(RESULTS), exist_ok=True)
    results = json.load(open(RESULTS, encoding="utf-8")) if os.path.exists(RESULTS) else {}
    for n in names:
        o, checks = run_case(n)
        results[n] = {"seconds": o["seconds"], "exit": o["exit"], "answer": o["result_text"][:300], "checks": checks}
        bad = [c for c in checks if c["ok"] is False]
        print(f"=== {n}  ({o['seconds']}s)  {'PASS' if not bad else 'FAIL'}")
        for c in checks:
            mark = {True: "ok  ", False: "FAIL", None: "info"}[c["ok"]]
            print(f"   {mark} {c['setting']:42} {c['check']:42} observed={json.dumps(c['observed'], ensure_ascii=False)[:110]}")
        with open(RESULTS, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
