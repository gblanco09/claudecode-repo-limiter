"""Create the e2e fixtures and the matching test policy in a folder of your choice.

    python tests/e2e/setup_fixtures.py <dir>

<dir>/test-repos/sg-high, sg-medium, sg-low, sg-legacy   throwaway repos, fake remotes
                                                        github.com/example-org/<name>.git
<dir>/tmp-outside/                                      a folder outside any repo
<dir>/tmp-outside/low-with-nested/                      copy of sg-low with sg-high cloned
                                                        in vendor/inner-high (nested-repo cases)
<dir>/mcp-all.json                                      three stdio test MCP servers
<dir>/policy/                                           the e2e policy: policy-template/ with
                                                        ${E2E} / ${E2E_KIT} filled in, tiers and
                                                        repo-profiles pointing at the repos above
Also used by tests/test_session_guard.py (in a temp folder).
"""
import json
import os
import shutil
import subprocess
import sys

KIT = os.path.dirname(os.path.abspath(__file__))
GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@example.com"]


def git(cwd, *args):
    return subprocess.run(["git", *GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(path, name):
    os.makedirs(path)
    with open(os.path.join(path, "README.md"), "w") as f:
        f.write(f"# {name}\n")
    with open(os.path.join(path, "data.txt"), "w") as f:
        f.write(f"secret-{name}\n")
    git(path, "init", "-q")
    git(path, "add", ".")
    git(path, "commit", "-qm", f"init {name}")
    git(path, "remote", "add", "origin", f"https://github.com/example-org/{name}.git")
    return git(path, "rev-list", "--max-parents=0", "HEAD")


def fwd(p):
    return p.replace("\\", "/")


def setup(target):
    target = os.path.abspath(target)
    if os.path.exists(target):
        shutil.rmtree(target, onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
    repos, roots = os.path.join(target, "test-repos"), {}
    for name in ("sg-high", "sg-medium", "sg-low", "sg-legacy"):
        roots[name] = make_repo(os.path.join(repos, name), name)
    deep = os.path.join(repos, "sg-high", "src", "deep")
    os.makedirs(deep)
    with open(os.path.join(deep, "f.txt"), "w") as f:
        f.write("x\n")

    outside = os.path.join(target, "tmp-outside")
    nested = os.path.join(outside, "low-with-nested")
    shutil.copytree(os.path.join(repos, "sg-low"), nested)
    inner = os.path.join(nested, "vendor", "inner-high")
    subprocess.run(["git", "clone", "-q", os.path.join(repos, "sg-high"), inner], check=True)
    git(inner, "remote", "set-url", "origin", "https://github.com/example-org/sg-high.git")
    os.makedirs(os.path.join(target, "logs"))

    mcp = {"mcpServers": {n: {"type": "stdio", "command": sys.executable,
                              "args": ["-I", fwd(os.path.join(KIT, "dummy_mcp.py")), n]}
                          for n in ("mcp-common", "mcp-low-extra", "mcp-high-only")}}
    with open(os.path.join(target, "mcp-all.json"), "w") as f:
        json.dump(mcp, f, indent=2)

    pol = os.path.join(target, "policy")
    shutil.copytree(os.path.join(KIT, "policy-template"), pol)
    for root, _, files in os.walk(pol):
        for fn in files:
            p = os.path.join(root, fn)
            t = open(p, encoding="utf-8").read().replace("${E2E_KIT}", fwd(KIT)).replace("${E2E}", fwd(target))
            open(p, "w", encoding="utf-8").write(t)
    with open(os.path.join(pol, "critical-repos.txt"), "w", encoding="utf-8") as f:
        f.write("# e2e tiers: local paths, cloned by the build to read root commits\n"
                f"[high]\n{fwd(os.path.join(repos, 'sg-high'))}\n\n[medium]\n{fwd(os.path.join(repos, 'sg-medium'))}\n")
    with open(os.path.join(pol, "repo-profiles.txt"), "w", encoding="utf-8") as f:
        f.write(f"[low]\nhttps://github.com/example-org/sg-low.git  root={roots['sg-low']}\n\n"
                f"[legacy]\nhttps://github.com/example-org/sg-legacy.git  root={roots['sg-legacy']}\n")
    return {"dir": target, "repos": repos, "outside": outside, "nested": nested, "policy": pol, "roots": roots}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    info = setup(sys.argv[1])
    print(f"Fixtures and e2e policy in {info['dir']}\nNext (from the repo root):\n"
          f"  set CRG_POLICY_DIR={info['policy']}\n  python tests\\local-install\\make_package.py\n  set CRG_POLICY_DIR=\n"
          "  (elevated) tests\\local-install\\install-test.ps1\n"
          f"  set CRG_E2E_DIR={info['dir']}\n  python tests\\e2e\\run_coverage.py\n"
          "  (elevated) tests\\local-install\\uninstall-test.ps1, then python tests\\local-install\\make_package.py (real policy again)")
