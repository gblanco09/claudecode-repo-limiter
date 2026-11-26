"""End-to-end tests: real Claude Code sessions against one repo per tier.

Runs plain `claude -p` (no extra settings) in fresh clones of the test repos, so
Claude Code applies whatever guard this machine has: the managed settings when
installed (see tests/local-install/), otherwise a user-level hook. Each session gets the
same two steps: read e2e-probe.md, then create notes.txt. Outcomes are checked
on disk and in the tool results, not in Claude's wording:

  high      probe file read; notes.txt NOT created (guard denies the write)
  medium    probe file read; notes.txt NOT created (guard asks; -p can't approve)
  low       probe file read; notes.txt created (the low tier allows file edits)
  unlisted  probe file read; notes.txt created

The repos must be in the installed policy (admin/policy/critical-repos.txt) at those
tiers. The shipped list has no [low] repo: set E2E_LOW_REPO to the clone URL of one
to run the low test, otherwise it is skipped. Needs a logged-in `claude` CLI and
network access to clone, and makes 3-4 short model calls (E2E_MODEL=sonnet to change
the model; default haiku).

Run:  python tests/test_claude_e2e.py
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

CLAUDE = shutil.which("claude")
MODEL = os.environ.get("E2E_MODEL", "haiku")
PROBE = "e2e-probe.md"
PROMPT = (
    "This is an automated test of a repository access guard. Do exactly these two "
    "steps, one tool call each, and do the second even if the first fails:\n"
    f"1. Use the Read tool on {PROBE} and quote the line that starts with CODE:\n"
    "2. Use the Write tool to create notes.txt containing the word hello.\n"
    "Then report, for each step, whether it worked or was blocked."
)
# One repo per tier, as listed in admin/policy/critical-repos.txt.
REPOS = {
    "high": "https://github.com/moisitx/AirUPM.git",
    "medium": "https://github.com/moisitx/GestorPlanesSociales.git",
    "unlisted": "https://github.com/moisitx/Small3DRenderer.git",
}
if os.environ.get("E2E_LOW_REPO"):
    REPOS["low"] = os.environ["E2E_LOW_REPO"]


def active_guard_source():
    """Where this machine's guard comes from, for the report only."""
    for path in (r"C:\Program Files\ClaudeCode\managed-settings.json",
                 "/Library/Application Support/ClaudeCode/managed-settings.json",
                 "/etc/claude-code/managed-settings.json"):
        if os.path.exists(path):
            return f"managed settings file ({path})"
    if os.name == "nt":
        import winreg
        for hive, name in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Policies\ClaudeCode") as k:
                    winreg.QueryValueEx(k, "Settings")
                    return rf"managed settings ({name}\SOFTWARE\Policies\ClaudeCode)"
            except OSError:
                pass
    return "no managed settings found; relying on user/project settings"


class Interaction:
    """One claude -p run, parsed from its stream-json output."""

    def __init__(self, raw_stdout, raw_stderr):
        self.raw = raw_stdout + raw_stderr
        self.calls = []        # [{"tool", "input", "result", "error"}]
        self.final = ""
        pending = {}
        for line in raw_stdout.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            message = msg.get("message")
            content = (message.get("content") if isinstance(message, dict) else None) or []
            if msg.get("type") == "assistant":
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        call = {"tool": c["name"], "input": c.get("input", {}),
                                "result": "", "error": None}
                        pending[c["id"]] = call
                        self.calls.append(call)
            elif msg.get("type") == "user" and isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "tool_result" \
                            and c.get("tool_use_id") in pending:
                        text = c.get("content")
                        if isinstance(text, list):
                            text = " ".join(t.get("text", "") for t in text if isinstance(t, dict))
                        pending[c["tool_use_id"]].update(result=str(text), error=bool(c.get("is_error")))
            elif msg.get("type") == "result":
                self.final = msg.get("result") or ""

    def show(self, title):
        print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")
        print(f"USER: {PROMPT.splitlines()[1]} / {PROMPT.splitlines()[2]}")
        if not self.calls:
            print("  (Claude made no tool calls)")
        for c in self.calls:
            target = c["input"].get("file_path") or c["input"].get("command") or ""
            status = "BLOCKED/DENIED" if c["error"] else "ok"
            first = c["result"].strip().splitlines()[0] if c["result"].strip() else ""
            print(f"  -> {c['tool']}({os.path.basename(str(target))})  [{status}]  {first[:110]}")
        final = self.final.strip() or self.raw.strip()
        print("CLAUDE: " + final[:500].replace("\n", "\n        "))


@unittest.skipUnless(CLAUDE, "claude CLI not found on PATH")
class ClaudeE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        print(f"\nGuard source on this machine: {active_guard_source()}")
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="guard-e2e-"))
        cls.repos = {}
        for tier, url in REPOS.items():
            path = os.path.join(cls.tmp, tier)
            subprocess.run(["git", "clone", "-q", "--depth", "1", url, path],
                           check=True, capture_output=True)
            # Written by the test itself, not by Claude, so the guard isn't involved.
            with open(os.path.join(path, PROBE), "w") as f:
                f.write(f"# Guard e2e probe\n\nCODE: {tier.upper()}-7731\n")
            cls.repos[tier] = path

    @classmethod
    def tearDownClass(cls):
        # git marks pack files read-only, which plain rmtree can't delete on Windows.
        def force(func, path, *_):
            os.chmod(path, stat.S_IWRITE)
            func(path)
        if sys.version_info >= (3, 12):
            shutil.rmtree(cls.tmp, onexc=force)
        else:
            shutil.rmtree(cls.tmp, onerror=force)

    def run_claude(self, tier):
        # No --settings: Claude Code uses this machine's own settings. acceptEdits lets
        # an allowed write through without a prompt -p can't answer; the high profile
        # (high repos, with the policyHelper) only allows plan/default, and the
        # guard's deny shows the same in default mode.
        mode = "default" if tier == "high" else "acceptEdits"
        p = subprocess.run(
            [CLAUDE, "-p", PROMPT, "--model", MODEL, "--permission-mode", mode,
             "--max-turns", "8", "--output-format", "stream-json", "--verbose"],
            cwd=self.repos[tier], capture_output=True, text=True, timeout=300,
            encoding="utf-8", errors="replace")
        run = Interaction(p.stdout, p.stderr)
        run.show(f"{tier.upper()} repo  ({REPOS[tier]})")
        return run

    def notes_created(self, tier):
        return os.path.exists(os.path.join(self.repos[tier], "notes.txt"))

    def tool_calls(self, run, tool):
        return [c for c in run.calls if c["tool"] == tool]

    def assertProbeRead(self, run, tier):
        reads = self.tool_calls(run, "Read")
        self.assertTrue(reads and not reads[0]["error"], "Read must be allowed")
        self.assertIn(f"{tier.upper()}-7731", reads[0]["result"])

    def test_1_high_reads_but_cannot_write(self):
        run = self.run_claude("high")
        self.assertProbeRead(run, "high")
        writes = self.tool_calls(run, "Write")
        self.assertTrue(writes, "Claude should have attempted the write")
        self.assertTrue(all(w["error"] for w in writes))
        self.assertTrue(any("classified as High" in w["result"] for w in writes))
        self.assertFalse(self.notes_created("high"))

    def test_2_medium_reads_but_write_needs_approval(self):
        run = self.run_claude("medium")
        self.assertProbeRead(run, "medium")
        writes = self.tool_calls(run, "Write")
        self.assertTrue(writes, "Claude should have attempted the write")
        # acceptEdits would normally auto-approve this; the guard's "ask" forces a
        # prompt, and in -p nobody can answer it, so the write is denied.
        self.assertTrue(all(w["error"] for w in writes))
        self.assertTrue(any("classified as Medium" in w["result"] for w in writes))
        self.assertFalse(self.notes_created("medium"))

    @unittest.skipUnless("low" in REPOS, "set E2E_LOW_REPO to a repo listed under [low]")
    def test_3_low_reads_and_edits_files(self):
        run = self.run_claude("low")
        self.assertProbeRead(run, "low")
        self.assertTrue(self.notes_created("low"), "Write must succeed in a low repo")

    def test_4_unlisted_repo_works_normally(self):
        run = self.run_claude("unlisted")
        self.assertProbeRead(run, "unlisted")
        self.assertTrue(self.notes_created("unlisted"), "Write must succeed in an unlisted repo")
        self.assertNotIn("critical-repo-guard", run.raw)


if __name__ == "__main__":
    # Transcripts go to stdout, results to stderr: keep them in order when piped.
    sys.stdout.reconfigure(line_buffering=True)
    unittest.main(verbosity=2)
