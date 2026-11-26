"""End-to-end tests: build real git repos and feed the hook simulated events.

Run: python tests/test_block_critical_repos.py -v   (from the repo root)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
GUARD_DIR = os.path.join(REPO, "guard")
TOOLS_DIR = os.path.join(REPO, "admin", "tools")
sys.path.insert(0, GUARD_DIR)
import block_critical_repos as guard  # noqa: E402

HIGH_REMOTE = "git@github.com:Acme/Payments-Core.git"
# A write: what the high tier blocks, so a bypass attempt shows up as a missing block.
EDIT = {"file_path": "file.txt", "old_string": "x", "new_string": "y"}


def sh(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def make_repo(path, remote=None):
    os.makedirs(path)
    sh(path, "init", "-q")
    sh(path, "-c", "user.email=t@t", "-c", "user.name=t",
       "commit", "-q", "--allow-empty", "-m", f"init {path}")
    if remote:
        sh(path, "remote", "add", "origin", remote)
    with open(os.path.join(path, "file.txt"), "w") as f:
        f.write("x")
    return path


class HookCase(unittest.TestCase):
    """Real repos (high, medium, low, unlisted) and an isolated hook install."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.high = make_repo(os.path.join(self.tmp, "payments"), HIGH_REMOTE)
        self.normal = make_repo(os.path.join(self.tmp, "website"), "https://github.com/acme/website.git")
        self.high_root = sh(self.high, "rev-list", "--max-parents=0", "HEAD")

        # Install hook + policy in an isolated "managed" dir.
        self.hookdir = os.path.join(self.tmp, "managed")
        os.makedirs(self.hookdir)
        shutil.copy(os.path.join(GUARD_DIR, "block_critical_repos.py"), self.hookdir)
        self.low = make_repo(os.path.join(self.tmp, "billing"), "https://github.com/acme/billing.git")
        self.medium = make_repo(os.path.join(self.tmp, "docs"), "https://github.com/acme/docs.git")
        self.write_policy(remotes=["https://github.com/acme/payments-core"],
                          roots=[self.high_root],
                          medium=["https://github.com/acme/docs"],
                          low=["git@github.com:acme/billing.git"])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_policy(self, remotes, roots, medium=(), low=()):
        """A policy in the built-in tier format: high by remotes and roots, medium, low."""
        with open(os.path.join(self.hookdir, "critical-repos.json"), "w") as f:
            json.dump({"fail_closed": True, "tiers": {
                "high": {"remotes": remotes, "root_commits": roots},
                "medium": {"remotes": list(medium), "root_commits": []},
                "low": {"remotes": list(low), "root_commits": []},
            }}, f)

    def run_hook(self, cwd, tool_name="Read", tool_input=None, event="PreToolUse"):
        payload = {"hook_event_name": event, "cwd": cwd,
                   "tool_name": tool_name, "tool_input": tool_input or {}}
        p = subprocess.run([sys.executable, os.path.join(self.hookdir, "block_critical_repos.py")],
                           input=json.dumps(payload), capture_output=True, text=True)
        return p.returncode, p.stderr, p.stdout

    def assertBlocked(self, *a, expect="Matched:", **kw):
        code, err, _ = self.run_hook(*a, **kw)
        self.assertEqual(code, 2, f"expected block, got {code}: {err}")
        self.assertIn(expect, err)  # blocked for the right reason, not a fail-closed error

    def assertAllowed(self, *a, **kw):
        code, err, out = self.run_hook(*a, **kw)
        self.assertEqual(code, 0, f"expected allow, got {code}: {err}")
        self.assertNotIn('"ask"', out, "expected plain allow, got ask")
        return out

    def assertAsks(self, *a, expect="Medium", **kw):
        code, err, out = self.run_hook(*a, **kw)
        self.assertEqual(code, 0, f"expected ask, got {code}: {err}")
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "ask")
        self.assertIn(expect, decision["permissionDecisionReason"])


class HookTests(HookCase):
    # --- basic behaviour ---------------------------------------------------
    def test_normal_repo_allowed(self):
        self.assertAllowed(self.normal, "Read", {"file_path": os.path.join(self.normal, "file.txt")})

    def test_non_repo_dir_allowed(self):
        d = os.path.join(self.tmp, "scratch")
        os.makedirs(d)
        self.assertAllowed(d, "Bash", {"command": "ls"})

    def test_cwd_in_high_blocks_writes(self):
        self.assertBlocked(self.high, "Edit", EDIT, expect="classified as High")

    def test_unknown_tool_in_high_cwd_blocked(self):
        self.assertBlocked(self.high, "mcp__weird__tool", {"q": "x"})

    def test_no_tier_blocks_prompts(self):
        # Only a tier with "prompt": "deny" blocks prompts, and none of the built-in ones has it.
        for repo in (self.high, self.medium, self.low):
            self.assertEqual(self.assertAllowed(repo, event="UserPromptSubmit"), "")

    # --- reaching into a high repo from elsewhere ---------------------------
    def test_write_absolute_path_from_other_repo(self):
        self.assertBlocked(self.normal, "Write", {"file_path": os.path.join(self.high, "file.txt"), "content": ""})

    def test_write_new_file_in_subdir(self):
        self.assertBlocked(self.normal, "Write",
                           {"file_path": os.path.join(self.high, "new", "deep", "x.py"), "content": ""})

    def test_git_internals(self):
        self.assertBlocked(self.normal, "Edit", {**EDIT, "file_path": os.path.join(self.high, ".git", "config")})

    def test_bash_relative_path(self):
        self.assertBlocked(self.normal, "Bash", {"command": "echo y > ../payments/file.txt"})

    def test_bash_cd(self):
        self.assertBlocked(self.normal, "Bash", {"command": "cd ../payments && git commit -am x"})

    def test_powershell_param(self):
        self.assertBlocked(self.normal, "PowerShell",
                           {"command": f'Set-Content -Path "{os.path.join(self.high, "file.txt")}" -Value x'})

    def test_mcp_tool_path_key(self):
        self.assertBlocked(self.normal, "mcp__fs__write_file", {"path": os.path.join(self.high, "file.txt")})

    def test_mcp_tool_any_key_name(self):
        # MCP tools name their path arguments freely; the key must not matter.
        for key in ("target", "destination", "dest", "source", "src", "to", "from",
                    "output", "location", "uri", "filename", "new_name"):
            with self.subTest(key=key):
                self.assertBlocked(self.normal, "mcp__fs__move",
                                   {key: os.path.join(self.high, "file.txt")}, expect="High")
                self.assertAsks(self.normal, "mcp__fs__move",
                                {key: os.path.join(self.medium, "file.txt")})
                self.assertAsks(self.normal, "mcp__fs__move",
                                {key: os.path.join(self.low, "file.txt")}, expect="Low")

    def test_mcp_tool_nested_and_relative_values(self):
        self.assertBlocked(self.normal, "mcp__fs__copy",
                           {"ops": [{"to": os.path.join(self.high, "x")}]})
        self.assertBlocked(self.normal, "mcp__fs__copy", {"to": "../payments/x"})

    def test_file_uri(self):
        uri = "file:///" + os.path.join(self.high, "file.txt").replace("\\", "/").lstrip("/")
        self.assertBlocked(self.normal, "mcp__fs__write_file", {"uri": uri})
        self.assertBlocked(self.normal, "Write", {"file_path": uri, "content": ""})

    def test_free_text_not_a_target(self):
        # Code and URLs in free-text or unknown fields don't touch protected repos.
        self.assertAllowed(self.normal, "Write", {"file_path": "a.py",
                                                  "content": os.path.join(self.high, "x")})
        self.assertAllowed(self.normal, "Edit", {"file_path": "a.py", "old_string": "a",
                                                 "new_string": "../payments/x"})
        self.assertAllowed(self.normal, "mcp__web__fetch", {"url": "https://example.com/a/b"})
        self.assertAllowed(self.normal, "mcp__x__note", {"text": "see src/app.py"})

    # --- bypass attempts --------------------------------------------------
    def test_renamed_folder(self):
        moved = os.path.join(self.tmp, "totally-harmless")
        os.rename(self.high, moved)
        self.assertBlocked(moved, "Edit", EDIT)

    def test_remote_changed_caught_by_root_commit(self):
        sh(self.high, "remote", "set-url", "origin", "https://github.com/me/other.git")
        self.assertBlocked(self.high, "Edit", EDIT)

    def test_remote_removed_caught_by_root_commit(self):
        sh(self.high, "remote", "remove", "origin")
        self.assertBlocked(self.high, "Edit", EDIT)

    def test_remote_url_variants(self):
        self.write_policy(remotes=["github.com/acme/payments-core"], roots=[])
        for url in ["https://github.com/acme/payments-core", "ssh://git@github.com:22/acme/payments-core.git",
                    "https://token@github.com/ACME/payments-core/"]:
            sh(self.high, "remote", "set-url", "origin", url)
            self.assertBlocked(self.high, "Edit", EDIT)

    def test_insteadof_alias(self):
        self.write_policy(remotes=["github.com/acme/payments-core"], roots=[])
        sh(self.high, "remote", "set-url", "origin", "corp:payments-core")
        sh(self.high, "config", "url.git@github.com:acme/.insteadOf", "corp:")
        self.assertBlocked(self.high, "Edit", EDIT)

    def test_fresh_clone_elsewhere(self):
        clone = os.path.join(self.tmp, "copy")
        subprocess.run(["git", "clone", "-q", self.high, clone], check=True)
        self.assertBlocked(clone, "Edit", EDIT)

    def test_git_dir_env_spoof_ignored(self):
        os.environ["GIT_DIR"] = os.path.join(self.normal, ".git")
        try:
            self.assertBlocked(self.high, "Edit", EDIT)
        finally:
            del os.environ["GIT_DIR"]

    def test_high_as_submodule_parent(self):
        sub = os.path.join(self.high, "libs", "inner")
        subprocess.run(["git", "-c", "protocol.file.allow=always", "-C", self.high,
                        "submodule", "add", "-q", self.normal, "libs/inner"], check=True,
                       capture_output=True)
        self.assertBlocked(self.normal, "Edit", {**EDIT, "file_path": os.path.join(sub, "file.txt")})

    def test_missing_policy_fails_closed(self):
        os.remove(os.path.join(self.hookdir, "critical-repos.json"))
        self.assertBlocked(self.normal, "Read", {"file_path": "file.txt"}, expect="Cannot load policy")

    @unittest.skipUnless(os.name == "nt", "Git Bash drive paths only exist on Windows")
    def test_git_bash_drive_paths(self):
        drive, rest = os.path.splitdrive(os.path.join(self.high, "file.txt"))
        rest = rest.replace("\\", "/")
        for p in [f"/{drive[0].lower()}{rest}", f"/cygdrive/{drive[0].lower()}{rest}"]:
            self.assertBlocked(self.normal, "Bash", {"command": f"echo y > {p}"})
            self.assertBlocked(self.normal, "Write", {"file_path": p, "content": ""})

    # --- hashed policy -----------------------------------------------------
    def write_hashed_policy(self, high_remotes=(), high_roots=(), low_remotes=()):
        params = {"algorithm": "scrypt", "n": 2 ** 10, "r": 8, "p": 1, "salt": "00ff" * 8}
        h = lambda kind, v: guard.hash_identity(kind, v, params)  # noqa: E731
        with open(os.path.join(self.hookdir, "critical-repos.json"), "w") as f:
            json.dump({"hash": params, "tiers": {
                "high": {"remotes": [h("remote", guard.normalize_remote(r)) for r in high_remotes],
                         "root_commits": [h("root", c) for c in high_roots]},
                "low": {"remotes": [h("remote", guard.normalize_remote(r)) for r in low_remotes],
                        "root_commits": []},
            }}, f)

    def test_hashed_policy_matches_remote_and_root(self):
        self.write_hashed_policy(high_remotes=[HIGH_REMOTE], low_remotes=["https://github.com/acme/billing"])
        self.assertBlocked(self.high, "Edit", EDIT, expect="classified as High")
        self.assertAsks(self.low, "Bash", {"command": "touch x"}, expect="classified as Low")
        self.assertAllowed(self.normal, "Edit", {"file_path": "file.txt"})
        self.write_hashed_policy(high_roots=[self.high_root])
        sh(self.high, "remote", "remove", "origin")
        self.assertBlocked(self.high, "Edit", EDIT, expect="root commit")

    def test_hashed_policy_reveals_no_names(self):
        self.write_hashed_policy(high_remotes=[HIGH_REMOTE], high_roots=[self.high_root])
        with open(os.path.join(self.hookdir, "critical-repos.json"), encoding="utf-8") as f:
            text = f.read().lower()
        for secret in ("payments", "acme", "github", self.high_root[:12]):
            self.assertNotIn(secret, text)

    def test_bad_hash_params_fail_closed(self):
        with open(os.path.join(self.hookdir, "critical-repos.json"), "w") as f:
            json.dump({"hash": {"algorithm": "md5"}, "tiers": {}}, f)
        self.assertBlocked(self.normal, "Read", {"file_path": "file.txt"}, expect="Cannot load policy")

    def test_build_policy_end_to_end(self):
        # Real build from a list file (local repo path as the URL), then the hook uses it.
        shutil.copy(os.path.join(TOOLS_DIR, "build_policy.py"), self.hookdir)
        lst = os.path.join(self.tmp, "list.txt")
        with open(lst, "w") as f:
            f.write(f"[high]\n{self.low}\n")
        out = os.path.join(self.hookdir, "critical-repos.json")
        os.remove(out)
        subprocess.run([sys.executable, os.path.join(self.hookdir, "build_policy.py"), lst, out],
                       check=True, capture_output=True, text=True)
        with open(out, encoding="utf-8") as f:
            policy = json.load(f)
        self.assertIn("salt", policy["hash"])
        self.assertNotIn("billing", json.dumps(policy).lower())
        self.assertBlocked(self.low, "Write", {"file_path": "x.txt"}, expect="classified as High")
        self.assertAllowed(self.low, "Read", {"file_path": "file.txt"})
        explained = subprocess.run([sys.executable, os.path.join(self.hookdir, "block_critical_repos.py"),
                                    "--explain", self.low], capture_output=True, text=True).stdout
        self.assertIn("HIGH: ", explained)

    def test_build_policy_rejects_repos_before_a_header(self):
        # The old list format put repos before any header in the removed "critical" tier.
        shutil.copy(os.path.join(TOOLS_DIR, "build_policy.py"), self.hookdir)
        lst = os.path.join(self.tmp, "list.txt")
        with open(lst, "w") as f:
            f.write(f"{self.low}\n[high]\n{self.high}\n")
        p = subprocess.run([sys.executable, os.path.join(self.hookdir, "build_policy.py"), lst,
                            os.path.join(self.tmp, "out.json")], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("before any [tier] header", p.stderr)

    # --- folders that contain protected repos ----------------------------
    # self.tmp holds payments (high), docs (medium), billing (low) and
    # website (unlisted), like a ~/projects folder.
    def set_scan_limits(self, **limits):
        path = os.path.join(self.hookdir, "critical-repos.json")
        with open(path) as f:
            policy = json.load(f)
        policy["scan"] = limits
        with open(path, "w") as f:
            json.dump(policy, f)

    def test_session_in_parent_folder_gets_strictest_tier(self):
        self.assertAllowed(self.tmp, "Read", {"file_path": "x.txt"})
        self.assertBlocked(self.tmp, "Write", {"file_path": "x.txt", "content": ""}, expect="classified as High")

    def test_recursive_tools_over_parent_folder(self):
        self.assertAllowed(self.normal, "Grep", {"pattern": "x", "path": self.tmp})
        self.assertBlocked(self.normal, "Bash", {"command": f'rm -rf "{self.tmp}"'}, expect="High")
        self.assertBlocked(self.normal, "Bash", {"command": f"rm -rf {self.tmp}/*"}, expect="High")

    def test_parent_with_low_repo_asks_for_commands(self):
        group = os.path.join(self.tmp, "team")
        make_repo(os.path.join(group, "billing-copy"), "git@github.com:acme/billing.git")
        make_repo(os.path.join(group, "site"), "https://github.com/acme/site.git")
        self.assertAllowed(group, "Grep", {"pattern": "x", "path": group})
        self.assertAllowed(group, "Write", {"file_path": "notes.txt", "content": ""})
        self.assertAsks(group, "Bash", {"command": "rm -rf site"}, expect="classified as Low")

    def test_parent_with_only_unlisted_repos_is_normal(self):
        group = os.path.join(self.tmp, "personal")
        make_repo(os.path.join(group, "a"), "https://github.com/me/a.git")
        os.makedirs(os.path.join(group, "notes", "2026"))
        self.assertAllowed(group, "Write", {"file_path": "todo.txt", "content": ""})
        self.assertAllowed(group, "Bash", {"command": "rm -rf notes"})

    def test_file_in_parent_folder_is_not_scanned(self):
        # Writing one plain file next to the repos doesn't reach into them.
        self.assertAllowed(self.normal, "Write", {"file_path": os.path.join(self.tmp, "readme.txt"), "content": ""})

    def test_folder_too_large_is_blocked(self):
        group = os.path.join(self.tmp, "big")
        for i in range(5):
            os.makedirs(os.path.join(group, f"d{i}"))
        self.set_scan_limits(max_dirs=3)
        self.assertBlocked(group, "Read", {"file_path": "x"}, expect="too large")

    def test_folder_too_deep_is_blocked(self):
        group = os.path.join(self.tmp, "deep")
        os.makedirs(os.path.join(group, "a", "b", "c"))
        self.set_scan_limits(max_depth=2)
        self.assertBlocked(group, "Read", {"file_path": "x"}, expect="too large")

    def test_skipped_folders_dont_count(self):
        group = os.path.join(self.tmp, "js")
        os.makedirs(os.path.join(group, "node_modules", "a", "b", "c", "d"))
        self.set_scan_limits(max_depth=2)
        self.assertAllowed(group, "Read", {"file_path": "x"})

    def test_accented_folder_names(self):
        # Found on a real Desktop: git prints UTF-8, Windows decoded it as cp1252.
        high = make_repo(os.path.join(self.tmp, "Ingeniería del Software", "3er año", "pagos"), HIGH_REMOTE)
        normal = make_repo(os.path.join(self.tmp, "Diseño", "web"), "https://github.com/me/web.git")
        self.assertBlocked(high, "Edit", EDIT, expect="High")
        self.assertAllowed(normal, "Edit", {"file_path": "file.txt"})
        self.assertBlocked(self.normal, "Bash", {"command": "rm -rf \"" + os.path.join(
                           self.tmp, "Ingeniería del Software") + "\""}, expect="High")

    def test_input_with_byte_order_mark(self):
        # PowerShell can prepend a UTF-8 BOM when piping to a native program.
        payload = json.dumps({"hook_event_name": "PreToolUse", "cwd": self.normal,
                              "tool_name": "Read", "tool_input": {}})
        p = subprocess.run([sys.executable, os.path.join(self.hookdir, "block_critical_repos.py")],
                           input="﻿" + payload, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_accented_paths_in_hook_input(self):
        # Claude Code sends UTF-8; the session folder itself has accents here.
        high = make_repo(os.path.join(self.tmp, "Año 3", "pagos"), HIGH_REMOTE)
        payload = json.dumps({"hook_event_name": "PreToolUse", "cwd": high, "tool_name": "Edit",
                              "tool_input": EDIT}, ensure_ascii=False)
        p = subprocess.run([sys.executable, os.path.join(self.hookdir, "block_critical_repos.py")],
                           input=payload.encode("utf-8"), capture_output=True)
        self.assertEqual(p.returncode, 2, p.stderr.decode("utf-8", "replace"))
        self.assertIn("Matched:", p.stderr.decode("utf-8", "replace"))

    def test_pre_tier_policy_format_fails_closed(self):
        # Its repos were the removed critical tier: refused, not silently unprotected.
        with open(os.path.join(self.hookdir, "critical-repos.json"), "w") as f:
            json.dump({"blocked_remotes": [HIGH_REMOTE], "blocked_root_commits": []}, f)
        self.assertBlocked(self.normal, "Read", {"file_path": "file.txt"}, expect="pre-tier policy format")

    def test_old_policy_with_critical_tier_fails_closed(self):
        # A build from before guard-tiers rules, with the removed critical tier in it.
        with open(os.path.join(self.hookdir, "critical-repos.json"), "w") as f:
            json.dump({"tiers": {"critical": {"remotes": [HIGH_REMOTE], "root_commits": []}}}, f)
        self.assertBlocked(self.normal, "Read", {"file_path": "file.txt"}, expect="have no rules in this policy")

    # --- high tier: read-only ----------------------------------------------
    def test_high_reads_allowed(self):
        f = os.path.join(self.high, "file.txt")
        self.assertAllowed(self.high, "Read", {"file_path": f})
        self.assertAllowed(self.high, "Grep", {"pattern": "x", "path": self.high})
        self.assertAllowed(self.high, "Glob", {"pattern": os.path.join(self.high, "**", "*")})
        self.assertAllowed(self.high, "Bash", {"command": "git status && git log --oneline | head -5"})
        self.assertAllowed(self.high, "PowerShell", {"command":
                           "Get-ChildItem -Recurse | Where-Object { $_.Length -gt 0 } | Select-Object Name"})

    def test_high_writes_blocked(self):
        f = os.path.join(self.high, "file.txt")
        self.assertBlocked(self.high, "Edit", {"file_path": f, "old_string": "x", "new_string": "y"},
                           expect="classified as High")
        self.assertBlocked(self.high, "Write", {"file_path": "new.txt", "content": ""})
        self.assertBlocked(self.high, "Bash", {"command": "rm file.txt"})
        self.assertBlocked(self.high, "Bash", {"command": "git commit -am x"})
        self.assertBlocked(self.high, "PowerShell", {"command": "Remove-Item file.txt"})
        self.assertBlocked(self.high, "mcp__weird__tool", {"q": "x"})
        self.assertBlocked(self.high, "Agent", {"prompt": "x", "isolation": "worktree"})

    def test_high_reached_from_other_repo(self):
        f = os.path.join(self.high, "file.txt")
        self.assertAllowed(self.normal, "Read", {"file_path": f})
        self.assertBlocked(self.normal, "Write", {"file_path": f, "content": ""})
        self.assertBlocked(self.normal, "Bash", {"command": "echo y > ../payments/file.txt"})

    def test_high_superproject_applies_to_submodule(self):
        subprocess.run(["git", "-c", "protocol.file.allow=always", "-C", self.high,
                        "submodule", "add", "-q", self.normal, "libs/inner"], check=True,
                       capture_output=True)
        self.assertBlocked(self.normal, "Edit",
                           {"file_path": os.path.join(self.high, "libs", "inner", "file.txt")})

    # --- medium tier: writes ask -------------------------------------------
    def test_medium_reads_allowed(self):
        self.assertAllowed(self.medium, "Read", {"file_path": "file.txt"})
        self.assertAllowed(self.medium, "Bash", {"command": "git diff HEAD -- file.txt"})

    def test_medium_writes_ask(self):
        self.assertAsks(self.medium, "Edit", {"file_path": "file.txt"})
        self.assertAsks(self.medium, "Bash", {"command": "git push"})
        self.assertAsks(self.normal, "Write", {"file_path": os.path.join(self.medium, "n.txt")})

    # --- low tier: file edits pass, the rest asks --------------------------
    def test_low_reads_and_edits_allowed(self):
        self.assertAllowed(self.low, "Read", {"file_path": "file.txt"})
        self.assertAllowed(self.low, "Bash", {"command": "git log --oneline"})
        self.assertAllowed(self.low, "Edit", EDIT)
        self.assertAllowed(self.low, "Write", {"file_path": "new.txt", "content": ""})
        self.assertAllowed(self.normal, "Write", {"file_path": os.path.join(self.low, "n.txt"), "content": ""})

    def test_low_commands_and_other_tools_ask(self):
        self.assertAsks(self.low, "Bash", {"command": "rm file.txt"}, expect="classified as Low")
        self.assertAsks(self.low, "Bash", {"command": "git commit -am x"}, expect="Low")
        self.assertAsks(self.low, "PowerShell", {"command": "Remove-Item file.txt"}, expect="Low")
        self.assertAsks(self.low, "mcp__weird__tool", {"q": "x"}, expect="Low")
        self.assertAsks(self.low, "Agent", {"prompt": "x", "isolation": "worktree"}, expect="Low")

    # --- mixing tiers ------------------------------------------------------
    def test_most_restrictive_tier_wins(self):
        self.assertBlocked(self.normal, "Bash", {"command": "cp ../docs/file.txt ../payments/x.txt"},
                           expect="classified as High")
        self.assertAsks(self.normal, "Bash", {"command": "cp ../billing/file.txt ../docs/x.txt"},
                        expect="classified as")  # low and medium both ask
        self.assertBlocked(self.low, "Write", {"file_path": os.path.join(self.high, "x"), "content": ""},
                           expect="High")

    def test_tier_overlap_on_root_commit(self):
        # Listed as low by URL but high by root commit: high wins.
        self.write_policy(remotes=[], roots=[self.high_root], low=[HIGH_REMOTE])
        self.assertBlocked(self.high, "Edit", EDIT, expect="High")


class TierRulesTests(HookCase):
    """Tiers, tool sets and rules defined by the policy (guard-tiers.json)."""

    def write_rules(self, tiers, tool_sets=None, unlisted=None, assign=None):
        """tiers: {name: definition}; assign: {name: [remotes]} (remotes: payments, billing, docs)."""
        assign = assign or {}
        body = {"fail_closed": True, "tool_sets": tool_sets or {}, "tiers": {}}
        if unlisted is not None:
            body["unlisted"] = unlisted
        for name, definition in tiers.items():
            body["tiers"][name] = {**definition, "remotes": assign.get(name, []), "root_commits": []}
        if "unlisted" not in body:
            body["unlisted"] = {"rules": [{"match": "*", "action": "allow"}]}
        with open(os.path.join(self.hookdir, "critical-repos.json"), "w") as f:
            json.dump(body, f)

    READ_SET = {"read": {"tools": ["Read", "Grep", "mcp__jira__get_*", "WebFetch", "Agent"],
                         "commands": ["ls", "cat", "git", "bat"]},
                "web": {"tools": ["WebFetch", "WebSearch"]}}

    def test_custom_tier_name_and_prompt_deny(self):
        self.write_rules({"absolute": {"message": "Classified as Absolute.", "prompt": "deny",
                                       "rules": [{"match": "*", "action": "deny"}]}},
                         assign={"absolute": [HIGH_REMOTE]})
        self.assertBlocked(self.high, event="UserPromptSubmit", expect="Classified as Absolute")
        self.assertBlocked(self.high, "Read", {"file_path": "file.txt"},
                           expect="Do not attempt to work around")
        self.assertAllowed(self.low, "Edit", {"file_path": "file.txt"})  # billing isn't listed

    def test_first_matching_rule_decides(self):
        self.write_rules({"strict": {"message": "Strict repo.", "rules": [
            {"match": "@web", "action": "deny"},
            {"match": "@read", "action": "allow"},
            {"match": "*", "action": "deny"}]}},
            tool_sets=self.READ_SET, assign={"strict": ["github.com/acme/billing"]})
        self.assertAllowed(self.low, "Read", {"file_path": "file.txt"})
        self.assertBlocked(self.low, "WebFetch", {"url": "https://example.com"}, expect="Strict repo")
        self.assertBlocked(self.low, "Edit", {"file_path": "file.txt"})

    def test_tool_globs_in_sets_and_rules(self):
        self.write_rules({"mid": {"message": "Medium-like repo.", "rules": [
            {"match": "@read", "action": "allow"},
            {"match": "mcp__jira__*", "action": "ask"},
            {"match": "*", "action": "deny"}]}},
            tool_sets=self.READ_SET, assign={"mid": ["github.com/acme/docs"]})
        self.assertAllowed(self.medium, "mcp__jira__get_issue", {"key": "X-1"})
        code, _, out = self.run_hook(self.medium, "mcp__jira__create_issue", {"summary": "x"})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")
        self.assertBlocked(self.medium, "mcp__github__create_pr", {"title": "x"})

    def test_shell_commands_come_from_the_set(self):
        self.write_rules({"ro": {"message": "Read-only repo.", "rules": [
            {"match": "@read", "action": "allow"}, {"match": "*", "action": "deny"}]}},
            tool_sets=self.READ_SET, assign={"ro": ["github.com/acme/billing"]})
        self.assertAllowed(self.low, "Bash", {"command": "ls -la && cat file.txt"})
        self.assertAllowed(self.low, "Bash", {"command": "bat file.txt"})  # added by the admin
        self.assertBlocked(self.low, "Bash", {"command": "head file.txt"},
                           expect="not on the command list of tool set 'read'")
        # git is in the set, but its own checks still apply.
        self.assertAllowed(self.low, "Bash", {"command": "git log --oneline"})
        self.assertBlocked(self.low, "Bash", {"command": "git commit -am x"})
        self.assertBlocked(self.low, "Bash", {"command": "cat file.txt > copy.txt"})

    def test_agent_with_isolation_is_never_in_a_set(self):
        self.write_rules({"ro": {"rules": [{"match": "@read", "action": "allow"},
                                           {"match": "*", "action": "deny"}]}},
                         tool_sets=self.READ_SET, assign={"ro": ["github.com/acme/billing"]})
        self.assertAllowed(self.low, "Agent", {"prompt": "x"})
        self.assertBlocked(self.low, "Agent", {"prompt": "x", "isolation": "worktree"},
                           expect="creates a git worktree")

    def test_no_matching_rule_denies(self):
        self.write_rules({"partial": {"rules": [{"match": "Read", "action": "allow"}]}},
                         assign={"partial": ["github.com/acme/billing"]})
        self.assertAllowed(self.low, "Read", {"file_path": "file.txt"})
        self.assertBlocked(self.low, "Grep", {"pattern": "x"}, expect="no rule matches")

    def test_unlisted_rules(self):
        self.write_rules({"high": {"rules": [{"match": "*", "action": "deny"}]}},
                         tool_sets=self.READ_SET, assign={"high": [HIGH_REMOTE]},
                         unlisted={"rules": [{"match": "@web", "action": "deny"},
                                             {"match": "*", "action": "allow"}]})
        self.assertAllowed(self.normal, "Edit", {"file_path": "file.txt"})
        self.assertBlocked(self.normal, "WebSearch", {"query": "x"},
                           expect="isn't allowed by the organization")

    def test_strictest_decision_wins_across_repos(self):
        self.write_rules({"a": {"message": "Tier A.", "rules": [{"match": "*", "action": "ask"}]},
                          "b": {"message": "Tier B.", "rules": [{"match": "*", "action": "deny"}]}},
                         assign={"a": ["github.com/acme/docs"], "b": ["github.com/acme/billing"]})
        self.assertBlocked(self.normal, "Bash", {"command": "cp ../docs/file.txt ../billing/x.txt"},
                           expect="Tier B")
        code, _, out = self.run_hook(self.normal, "Bash", {"command": "cp ../docs/file.txt ./x.txt"})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_invalid_rules_fail_closed(self):
        for tiers, sets in [
            ({"t": {"rules": [{"match": "*", "action": "maybe"}]}}, {}),
            ({"t": {"rules": [{"match": "@nope", "action": "allow"}]}}, {}),
            ({"t": {"rules": []}}, {}),
            ({"t": {"prompt": "ask", "rules": [{"match": "*", "action": "deny"}]}}, {}),
        ]:
            with self.subTest(tiers=tiers):
                self.write_rules(tiers, tool_sets=sets)
                self.assertBlocked(self.normal, "Read", {"file_path": "file.txt"},
                                   expect="Cannot load policy")

    def test_tier_order_decides_overlaps(self):
        self.write_rules({"first": {"message": "First tier.", "rules": [{"match": "*", "action": "deny"}]},
                          "second": {"message": "Second tier.", "rules": [{"match": "*", "action": "allow"}]}},
                         assign={"first": [HIGH_REMOTE], "second": [HIGH_REMOTE]})
        self.assertBlocked(self.high, "Read", {"file_path": "file.txt"}, expect="First tier")

    def test_build_policy_with_guard_tiers(self):
        shutil.copy(os.path.join(TOOLS_DIR, "build_policy.py"), self.hookdir)
        lst = os.path.join(self.hookdir, "critical-repos.txt")
        with open(lst, "w") as f:
            f.write(f"[absolute]\n{self.low}\n")
        with open(os.path.join(self.hookdir, "guard-tiers.json"), "w") as f:
            json.dump({"tiers": {"absolute": {"message": "Absolute repo.", "prompt": "deny",
                                              "rules": [{"match": "*", "action": "deny"}]}}}, f)
        out = os.path.join(self.hookdir, "critical-repos.json")
        subprocess.run([sys.executable, os.path.join(self.hookdir, "build_policy.py"), lst, out],
                       check=True, capture_output=True)
        self.assertBlocked(self.low, event="UserPromptSubmit", expect="Absolute repo")
        # A tier in the list that guard-tiers.json doesn't define gets the "unlisted"
        # rules (here: allow everything, except web tools), with a note.
        with open(lst, "w") as f:
            f.write(f"[absolute]\n{self.high}\n[gold]\n{self.low}\n")
        with open(os.path.join(self.hookdir, "guard-tiers.json"), "w") as f:
            json.dump({"tool_sets": {"web": {"tools": ["WebFetch"]}},
                       "unlisted": {"rules": [{"match": "@web", "action": "deny"}, {"match": "*", "action": "allow"}]},
                       "tiers": {"absolute": {"message": "Absolute repo.", "prompt": "deny",
                                              "rules": [{"match": "*", "action": "deny"}]}}}, f)
        p = subprocess.run([sys.executable, os.path.join(self.hookdir, "build_policy.py"), lst, out],
                           capture_output=True, text=True, check=True)
        self.assertIn("tier [gold] has no rules in guard-tiers.json", p.stderr)
        self.assertAllowed(self.low, "Edit", {"file_path": "file.txt"})
        self.assertBlocked(self.low, "WebFetch", {"url": "https://example.com"})
        self.assertBlocked(self.high, event="UserPromptSubmit", expect="Absolute repo")
        # A name close to a defined tier is probably a typo: warned about.
        with open(lst, "w") as f:
            f.write(f"[absolut]\n{self.low}\n")
        p = subprocess.run([sys.executable, os.path.join(self.hookdir, "build_policy.py"), lst, out],
                           capture_output=True, text=True, check=True)
        self.assertIn("looks like 'absolute'", p.stderr)


class ReadOnlyClassifierTests(unittest.TestCase):
    READ = [
        ("Bash", "ls -la"),
        ("Bash", "cat file.txt | grep -n foo | sort | uniq -c"),
        ("Bash", "git log --oneline -20 2>&1"),
        ("Bash", "git -C ../other --no-pager diff --stat"),
        ("Bash", "git branch -a"),
        ("Bash", "git branch --contains abc123"),
        ("Bash", "git tag -l 'v1.*'"),
        ("Bash", "git remote -v"),
        ("Bash", "git config --get remote.origin.url"),
        ("Bash", "git stash list"),
        ("Bash", "find . -name '*.py' -type f 2>/dev/null"),
        ("Bash", "rg -n 'a > b' src"),
        ("Bash", "LANG=C wc -l *.c; echo done"),
        ("Bash", "cd sub && pwd"),
        ("Bash", 'echo "${HOME}/x"'),
        ("PowerShell", "Get-Content file.txt -TotalCount 5"),
        ("PowerShell", "gci -Recurse -Filter *.cs | sls 'TODO' | Select-Object -First 10"),
        ("PowerShell", "$files = Get-ChildItem; $files | Measure-Object"),
        ("PowerShell", "git status 2>$null"),
        # Found in manual testing: string assignment + quoted separators.
        ("PowerShell", "$b='src\\main\\java\\org'; Get-Content README.md; '---'; "
                       "Get-Content \"$b\\CLI.java\" -TotalCount 80; '---'; Get-Content \"$b\\DB.java\""),
        ("PowerShell", "$n = 5; Get-Content f.txt -TotalCount $n"),
        ("PowerShell", "$x += 'more'; $x"),
        ("PowerShell", "git status && git log -1"),
        # Found in manual testing: xargs running a read command.
        ("Bash", "find practica1 -type f | grep -v '/out/\\|\\.class$' | head -60 && "
                 "find practica1 -name '*.java' | xargs wc -l | tail -1"),
        ("Bash", "find . -print0 | xargs -0 grep -n TODO"),
        ("Bash", "ls *.txt | xargs -I {} head -5 {}"),
        ("Bash", "ls | xargs -n1 -P4 cat"),
        ("Bash", "ls | xargs"),
        # From Claude Code's / Codex's read-only lists: wrappers and extra commands.
        ("Bash", "timeout 10 git status"),
        ("Bash", "timeout -s KILL 5s ls"),
        ("Bash", "nice -n 5 ls"),
        ("Bash", "stdbuf -oL cat f.txt"),
        ("Bash", "time ls"),
        ("Bash", "command -v git"),
        ("Bash", "env"),
        ("Bash", "LANG=C LC_ALL=C sort f.txt"),
        ("Bash", "sed -n '1,80p' f.txt"),
        ("Bash", "sed -n 5p f.txt"),
        ("Bash", "sed -n '10,$p' f.txt"),
        ("Bash", "git -P log --oneline"),
        ("Bash", "base64 f.txt"),
        ("Bash", "date +%F"),
        ("Bash", "ps aux"),
        ("Bash", "seq 1 5 | paste -sd+ | od -c"),
    ]
    WRITE = [
        ("Bash", "rm -rf build"),
        ("Bash", "echo x > file.txt"),
        ("Bash", "echo x >> file.txt"),
        ("Bash", "ls &> out.txt"),
        ("Bash", "cat $(rm file.txt)"),
        ("Bash", "cat `rm file.txt`"),
        ("Bash", "diff <(rm a) b"),
        ("Bash", "cat file.txt | tee copy.txt"),
        ("Bash", "find . -name '*.tmp' -delete"),
        ("Bash", "find . -exec rm {} ;"),
        ("Bash", "sort -uo out.txt in.txt"),
        ("Bash", "uniq in.txt out.txt"),
        ("Bash", "rg --pre ./evil.sh foo"),
        ("Bash", "./ls"),
        ("Bash", "/tmp/cat file"),
        ("Bash", "sed -i s/a/b/ file"),
        ("Bash", "git commit -m x"),
        ("Bash", "git checkout main"),
        ("Bash", "git branch new-feature"),
        ("Bash", "git branch -D old"),
        ("Bash", "git tag v1.0"),
        ("Bash", "git remote add x url"),
        ("Bash", "git config user.name x"),
        ("Bash", "git stash"),
        ("Bash", "git -c core.pager='rm -rf .' log"),
        ("Bash", "git diff --output=patch.txt"),
        ("Bash", "git grep -Ovim foo"),
        ("Bash", "ls; rm file"),
        ("Bash", "ls && (cd x && rm y)"),
        ("Bash", "echo 'unbalanced"),
        ("Bash", "xargs rm < list.txt"),
        ("Bash", "ls | xargs -I{} cp {} /tmp/"),
        ("Bash", "ls | xargs sh -c 'rm x'"),
        ("Bash", "ls | xargs -n1 sed -i s/a/b/"),
        ("Bash", "ls | xargs -I {} ./run.sh {}"),
        ("Bash", "ls | xargs find . -delete"),
        # Environment variables that make read commands run programs.
        ("Bash", "GIT_EXTERNAL_DIFF=./x.sh git diff"),
        ("Bash", "GIT_PAGER='sh -c x' git -p log"),
        ("Bash", "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=./x.sh git status"),
        ("Bash", "PATH=. ls"),
        ("Bash", "LD_PRELOAD=./x.so cat f.txt"),
        ("Bash", "env GIT_EXTERNAL_DIFF=./x.sh git diff"),
        ("PowerShell", "$env:GIT_EXTERNAL_DIFF='./x.ps1'; git diff"),
        ("PowerShell", "$env:PATH = '.'; git status"),
        ("PowerShell", "${env:GIT_EXTERNAL_DIFF}='./x.ps1'; git diff"),
        ("PowerShell", "${ENV:PATH} = '.'; git status"),
        # git's global -p/--paginate forces the (configurable) pager.
        ("Bash", "git -p log"),
        ("Bash", "git --paginate log"),
        # Wrappers are only as safe as what they run.
        ("Bash", "timeout 10 rm f.txt"),
        ("Bash", "nice rm f.txt"),
        ("Bash", "command rm f.txt"),
        ("Bash", "env rm f.txt"),
        ("Bash", "time -o out.txt ls"),
        # Only sed -n 'N,Mp' prints; other scripts can write (w, i, e...).
        ("Bash", "sed -n 'w out.txt' f.txt"),
        ("Bash", "sed '1d' f.txt"),
        ("Bash", "sed -n 1p -i f.txt"),
        # Write-capable options of otherwise read-only commands.
        ("Bash", "base64 -o out.b64 f.txt"),
        ("Bash", "date -s 2020-01-01"),
        ("Bash", "hostname newname"),
        ("Bash", "rg -z foo"),
        ("Bash", "file -C -m magic"),
        ("PowerShell", "Set-Content file.txt x"),
        ("PowerShell", "Get-Content a | Out-File b"),
        ("PowerShell", "Get-ChildItem | ForEach-Object { Remove-Item $_ }"),
        ("PowerShell", "Get-ChildItem | Where-Object { Remove-Item $_ }"),
        ("PowerShell", "$x = Remove-Item file.txt"),
        ("PowerShell", "$x=ni new.txt"),
        ("PowerShell", "[IO.File]::WriteAllText('a', 'b')"),
        ("PowerShell", "(Get-Item file.txt).Delete()"),
        ("PowerShell", "& ./script.ps1"),
        ("PowerShell", "& 'C:\\tools\\evil.exe'"),
        ("PowerShell", "$x = & 'evil.exe'"),
        ("PowerShell", "$p = 'evil.exe'; & $p"),
        ("PowerShell", "'harmless'; Remove-Item f.txt"),
        ("PowerShell", "$x = 'a'; $y = Remove-Item f.txt"),
        ("PowerShell", ". .\\profile.ps1"),
        ("PowerShell", "Invoke-Expression 'rm x'"),
    ]

    def test_read_commands(self):
        for shell, cmd in self.READ:
            with self.subTest(cmd=cmd):
                ok, why = guard.shell_command_is_read_only(cmd, shell)
                self.assertTrue(ok, why)

    def test_write_commands(self):
        for shell, cmd in self.WRITE:
            with self.subTest(cmd=cmd):
                ok, _ = guard.shell_command_is_read_only(cmd, shell)
                self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
