"""Offline CLI tests with isolated Git config and an allowlisted PATH."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

# Text for negative fixtures only. All test I/O stays under the home directory.
SYSTEM_TMP = "/" + "tmp"
ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "hooks"
GUARD = ROOT / "bin/charter"
TARGETS = (".", "app", "app/tools/sdk", "library", "tools/cli", "group/tools/helper")


sys.path.insert(0, str(ROOT / "src"))
from agent_charter.workflow.git.worktrees import location_issue


class GuardCase(unittest.TestCase):
    def setUp(self):
        tmp_root = Path.home() / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=tmp_root, prefix="charter-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "workspace root"
        self.bin = self.base / ".local/bin"
        self.bin.mkdir(parents=True)
        (self.bin / "git").symlink_to(shutil.which("git"))
        (self.bin / "python3").symlink_to(sys.executable)
        (self.base / "tmp").mkdir()
        self.env = dict(HOME=str(self.base), TMPDIR=str(self.base / "tmp"), PATH=str(self.bin),
                        WORKSPACES_ROOT=str(self.root), GIT_CONFIG_NOSYSTEM="1",
                        PYTHONDONTWRITEBYTECODE="1")
        self.stub("gh", """
case "$*" in "auth status --hostname github.com"*--no-refresh*) ;; *) exit 2;; esac
echo '  ✓ Logged in to github.com account octocat (keyring)' >&2
echo 'Token: sentinel'
echo 'Authorization: Bearer sentinel' >&2
exit "$GH_RC"
""")
        self.env["GH_RC"] = "0"
        self.stub("glab", """
[ "$*" = "auth status --hostname $4" ] || exit 2
echo "$4" >> "$HOME/probes"
echo "✓ Logged in to $4 as labuser (keyring)"
echo 'password=sentinel secret=sentinel' >&2
""")
        self.stub("gitleaks", """
[ "$*" = version ] && exit 0
[ "$*" = 'git --pre-commit --staged --redact --no-banner .' ] || exit 2
exit "$SCAN_RC"
""")
        self.env["SCAN_RC"] = "0"
        self.env["GIT_ALLOW_PROTOCOL"] = ""
        self.git(self.root, "init", "-q", "-b", "feature", self.root)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def git(self, repo, *args):
        return subprocess.check_output(["git", *args], cwd=repo if repo.exists() else self.base,
                                       env=self.env, stdin=subprocess.DEVNULL, text=True).strip()

    def cli(self, *args, rc=0, program=GUARD, cwd=None):
        command = [program, "git"] if program.resolve() == GUARD.resolve() else [program]
        proc = subprocess.run([*command, *args], cwd=cwd or self.root, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(proc.returncode, rc, proc)
        for value in ("sentinel", "token", "authorization", "password", "secret", "octocat", "labuser"):
            self.assertNotIn(value, (proc.stdout + proc.stderr).lower())
        return proc.stdout

    def doctor(self, rc=0):
        data = json.loads(self.cli("doctor", "--repo", ".", "--json", rc=rc))
        self.assertEqual(data["ok"], rc == 0)
        return data

    def scan_fixture(self):
        # Model the three data sources independently, with a harmless marker.
        self.stub("gitleaks", """
case "$*" in
  version) exit 0 ;;
  "git --log-opts="*" --redact --no-banner .")
    opts=${2#--log-opts=}
    data=$(git log -p $opts --) || exit 2 ;;
  "git --pre-commit --staged --redact --no-banner .")
    data=$(git diff --cached) || exit 2 ;;
  "dir --redact --no-banner .")
    data=""
    if [ -f sample ]; then read -r data < sample; fi ;;
  *) exit 2 ;;
esac
case "$data" in *SCAN_MARKER*) echo sentinel >&2; exit 1 ;; esac
""")
        return self.root / "sample"

    def commit(self):
        self.git(self.root, "add", "-A")
        self.git(self.root, "-c", "user.name=Tester", "-c", "user.email=test@example.org",
                 "commit", "-qm", "Record fixture changes", "--allow-empty")
        return self.git(self.root, "rev-parse", "HEAD")


class GuardTests(GuardCase):
    def test_install_defaults_and_idempotence(self):
        for rel in TARGETS[1:]:
            self.git(self.root, "init", "-q", rel)
        self.git(self.root, "init", "-q", "app/unrelated")
        self.assertEqual(self.cli("install").count("OK:"), len(TARGETS))
        config = self.root / ".git/config"
        before = config.stat().st_mtime_ns
        self.cli("install")
        self.assertEqual(before, config.stat().st_mtime_ns)
        for rel in TARGETS:
            self.assertEqual(self.git(self.root / rel, "config", "--local", "--get-all",
                                      "core.hooksPath"), str(HOOKS))
        data = json.loads(self.cli("doctor", "--json"))
        self.assertEqual(len(data["repos"]), len(TARGETS))

    def test_scan_dir_installs_sorted_unique_targets_and_skips_symlinks(self):
        for rel in TARGETS[1:]:
            self.git(self.root, "init", "-q", rel)
        self.git(self.root, "init", "-q", "app/unrelated")
        self.git(self.root, "init", "-q", ".git/tools/hidden")
        (self.root / "plain").mkdir()
        (self.root / "loop").symlink_to(self.root)
        (self.root / "tools/cycle").symlink_to(self.root / "tools/cycle")
        (self.root / "app/tools/alias").symlink_to(self.root / "app/unrelated")
        (self.root / "plain/tools").symlink_to(self.root / "app")
        self.env["CHARTER_REPOS"] = str(self.root / "app/unrelated")
        targets = sorted(self.root / rel for rel in TARGETS)
        for changed in (len(targets), 0):
            out = self.cli("install", "--scan-dir", self.root, cwd=self.base)
            self.assertEqual([line.split(" -> ")[0][4:] for line in out.splitlines()
                              if line.startswith("OK: ")], list(map(str, targets)))
            self.assertIn(f"found={len(targets)} installed={changed} "
                          f"unchanged={len(targets) - changed} failed=0", out)
        for repo in targets:
            hooks = Path(self.git(repo, "config", "--local", "--get", "core.hooksPath"))
            self.assertTrue((hooks / "pre-commit").is_file())
            self.assertTrue((hooks.parent / "bin/charter").is_file())
            if (ROOT / ".git").is_file():
                self.assertNotEqual(hooks, HOOKS)
        for rel in ("app/unrelated", ".git/tools/hidden"):
            self.assertNotIn("hookspath", (self.root / rel / ".git/config").read_text().lower())

    def test_scan_dir_errors_and_no_fallback(self):
        empty = self.base / "empty"
        empty.mkdir()
        for path in (self.base / "missing", empty, self.root / ".git"):
            proc = subprocess.run([GUARD, "git", "install", "--scan-dir", path], cwd=self.base,
                                  env=self.env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1, proc)
            self.assertIn(str(path), proc.stderr)
        self.cli("install", "--scan-dir", self.root, ".", rc=2)
        self.cli("install", "--scan-dir", self.root, "--repo", ".", rc=2)
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])

    def test_scan_dir_reports_failed_repo_and_checks_remaining_targets(self):
        broken = self.root / "broken"
        (broken / ".git").mkdir(parents=True)
        self.git(self.root, "init", "-q", "locked")
        (self.root / "locked/.git/config.lock").touch()
        self.git(self.root, "init", "-q", "later")
        proc = subprocess.run([GUARD, "git", "install", "--scan-dir", self.root], cwd=self.base,
                              env=self.env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc)
        self.assertIn(str(broken), proc.stderr)
        self.assertIn(str(self.root / "locked"), proc.stderr)
        self.assertIn("found=4 installed=2 unchanged=0 failed=2", proc.stdout)
        self.assertIn(f"OK: {self.root / 'later'}", proc.stdout)

    def test_optional_and_explicit_targets(self):
        self.git(self.root, "init", "-q", "child")
        (self.root / "plain").mkdir()
        out = self.cli("install", "child", "missing", "plain")
        self.assertEqual(out.count("OK:"), 1)
        self.assertEqual(self.git(self.root / "child", "config", "core.hooksPath"), str(HOOKS))
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])
        self.cli("install")
        self.assertEqual(self.cli("doctor").count("local-only"), 2)

    def test_symlink_and_local_only(self):
        link = self.bin / "guard"
        link.symlink_to(GUARD)
        self.cli("install", ".", program=link)
        self.assertEqual(self.git(self.root, "config", "core.hooksPath"), str(HOOKS))
        self.assertIn("local-only", self.cli("doctor", "--repo", ".", program=link))
        self.cli("check", program=link)

    def test_routes_and_sanitized_accounts(self):
        self.cli("install")
        self.git(self.root, "remote", "add", "origin", "git@github.com:org/project")
        for url, route in (("git@github.com:org/project", "gh"),
                           ("ssh://git@gitlab.example.com:2222/path", "glab"),
                           ("https://github.com.example/path", "glab"),
                           ("https://alice:sentinel@example.org/github.com", "glab"),
                           ("file:///repo", "other")):
            self.git(self.root, "remote", "set-url", "origin", url)
            data = self.doctor()
            self.assertEqual(data["repos"][0]["routes"], [route])
            if route != "other":
                self.assertEqual(data["tools"][route]["account"], "o***" if route == "gh" else "l***")
                self.assertEqual(set(data["tools"]), {"git", "gitleaks", route})
            self.assertIn(route, self.cli("doctor", "--repo", "."))

    def test_mixed_push_url_warns_without_failure(self):
        self.cli("install")
        self.git(self.root, "remote", "add", "origin", "git@gitlab.example.com:org/project")
        self.git(self.root, "remote", "set-url", "--push", "origin", "https://sentinel@github.com/p")
        repo = self.doctor()["repos"][0]
        self.assertEqual(repo["routes"], ["gh", "glab"])
        self.assertIn("WARN", repo["warnings"][0])
        self.assertIn("WARN", self.cli("doctor", "--repo", "."))

    def test_bad_hooks_and_explicit_nonrepo(self):
        self.git(self.root, "config", "core.hooksPath", ".git/hooks")
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])
        self.cli("doctor", "--repo", self.base, rc=1)
        self.env["HOOKS_DIR"] = str(self.bin)
        self.cli("install", rc=1)

    def test_inherited_git_environment_cannot_redirect_install(self):
        child = self.root / "child"
        self.git(self.root, "init", "-q", child)
        self.env["GIT_DIR"] = str(self.root / ".git")
        self.cli("install", child)
        del self.env["GIT_DIR"]
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])
        self.assertEqual(self.git(child, "config", "core.hooksPath"), str(HOOKS))

    def test_broken_git_dir_does_not_target_parent(self):
        child = self.root / "broken"
        (child / ".git").mkdir(parents=True)
        self.cli("install", child, rc=1)
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])
        self.cli("install", self.root)
        self.cli("doctor", rc=1)

    def test_multiple_remotes_do_not_expose_names_or_urls(self):
        self.cli("install")
        self.git(self.root, "remote", "add", "public", "https://github.com/org/repo")
        self.git(self.root, "remote", "add", "sentinel", "git@gitlab.example.com:org/repo")
        self.assertIn("WARN", self.cli("doctor", "--repo", "."))

    def test_auth_failure_and_missing_tool(self):
        self.cli("install")
        self.git(self.root, "remote", "add", "origin", "git@github.com:org/repo")
        self.env["GH_RC"] = "1"
        self.assertFalse(self.doctor(1)["tools"]["gh"]["logged_in"])
        self.env["GH_RC"] = "0"
        (self.bin / "gitleaks").unlink()
        self.assertFalse(self.doctor(1)["tools"]["gitleaks"]["ok"])
        self.cli("check", rc=1)

    def test_no_false_success_from_diagnostic_lines(self):
        self.cli("install")
        self.git(self.root, "remote", "add", "origin", "git@gitlab.example.com:org/repo")
        self.stub("glab", "echo 'not logged in; password=sentinel' >&2\n")
        self.assertFalse(self.doctor(1)["tools"]["glab"]["logged_in"])

    def test_check_uses_index_and_scanner(self):
        file = self.root / "data"
        file.write_text(f"{SYSTEM_TMP}/unsafe\n")
        self.git(self.root, "add", "data")
        file.write_text("safe\n")
        self.assertIn("default-tmp-path", self.cli("check", "--repo", self.root, cwd=self.base, rc=1))
        self.git(self.root, "add", "data")
        self.cli("check")
        self.env["SCAN_RC"] = "1"
        self.assertIn("FAIL gitleaks", self.cli("check", rc=1))

    def test_check_range_uses_committed_alias_and_added_lines(self):
        self.scan_fixture()
        source = self.root / "job file.py"
        source.write_text("from tempfile import mkdtemp as create\ncreate()\n")
        self.commit()
        source.write_text(source.read_text() + "create(dir=root)\n")
        self.commit()
        self.cli("check", "--range", "HEAD~1..HEAD")
        source.write_text(source.read_text() + "create()\n")
        self.commit()
        source.write_text("pass\n")
        self.git(self.root, "add", "-A")
        out = self.cli("check", "--range", "HEAD~1..HEAD", "--repo", self.root, cwd=self.base, rc=1)
        self.assertIn("job file.py:4 [bare-mkdtemp]", out)

    def test_check_range_rename_delete_and_intermediate_violation(self):
        self.scan_fixture()
        doc = self.root / "example.md"
        doc.write_text("import tempfile as t\nt.mkstemp()\n")
        self.commit()
        renamed = self.root / "job.py"
        doc.rename(renamed)
        self.commit()
        renamed.unlink()
        self.commit()
        self.cli("check", "--range", "HEAD~1..HEAD")
        out = self.cli("check", "--range", "HEAD~2..HEAD", rc=1)
        self.assertIn("job.py:2 [bare-mkstemp]", out)

    def test_check_range_path(self):
        self.scan_fixture()
        self.commit()
        (self.root / "notes.md").write_text("/Use\x72s/" + "developer/data\n")
        self.commit()
        out = self.cli("check", "--range", "HEAD~1...HEAD", rc=1)
        self.assertIn("hardcoded-user-path", out)

    def test_check_range_leak_and_excluded_history(self):
        sample = self.scan_fixture()
        self.commit()
        sample.write_text("SCAN_MARKER\n")
        self.commit()
        self.commit()
        self.cli("check", "--range", "HEAD~1..HEAD")
        self.assertIn("FAIL gitleaks (range)", self.cli("check", "--range", "HEAD~2..HEAD", rc=1))

    def test_check_range_errors(self):
        self.commit()
        for value in ("", "HEAD", "missing..HEAD", "HEAD..missing", "--all..HEAD", "HEAD..HEAD --all"):
            with self.subTest(value=value):
                result = json.loads(self.cli("check", "--range=" + value, "--json", rc=1))
                self.assertFalse(result["ok"])
                self.assertIn("invalid Git revision range", result["messages"][0])
        self.assertIn("Git worktree", self.cli("check", "--range", "HEAD..HEAD", "--repo", self.base, rc=1))
        self.cli("check", "--range", "HEAD..HEAD", "--all", rc=2)

    def test_check_all_history_in_other_branch(self):
        sample = self.scan_fixture()
        self.commit()
        self.git(self.root, "checkout", "-qb", "other")
        sample.write_text("SCAN_MARKER\n")
        self.commit()
        self.git(self.root, "checkout", "-q", "feature")
        self.assertIn("FAIL gitleaks (history)", self.cli("check", "--all", rc=1))

    def test_check_all_untracked_and_index_only(self):
        sample = self.scan_fixture()
        self.commit()
        sample.write_text("TemporaryDirectory()\n")
        self.cli("check", "--all")
        sample.write_text("SCAN_MARKER\n")
        self.assertIn("FAIL gitleaks (working tree)", self.cli("check", "--all", rc=1))
        self.git(self.root, "add", "sample")
        sample.write_text("safe\n")
        self.assertIn("FAIL gitleaks (staged)", self.cli("check", "--all", rc=1))

    def test_check_json_and_missing_scanner(self):
        self.scan_fixture()
        self.commit()
        for mode, args in (("staged", []), ("range", ["--range", "HEAD..HEAD"]), ("all", ["--all"])):
            data = json.loads(self.cli("check", "--json", *args))
            self.assertEqual(data["mode"], mode)
            self.assertTrue(data["ok"])
            self.assertTrue(data["messages"])
        (self.bin / "gitleaks").unlink()
        for args in ([], ["--range", "HEAD..HEAD"], ["--all"]):
            self.assertIn("gitleaks not found", self.cli("check", *args, rc=1))

    def test_main_warn_only_and_nonrepo_fails(self):
        self.git(self.root, "symbolic-ref", "HEAD", "refs/heads/main")
        self.assertIn("WARN main", self.cli("check"))
        self.cli("check", "--repo", self.base, rc=1)

    def test_missing_scanner_blocks_both_hooks(self):
        (self.bin / "gitleaks").unlink()
        self.cli("hook", "pre-commit", rc=1)
        self.cli("hook", "pre-push", rc=1)

    def test_help_and_argument_errors(self):
        for args in ([], ["install"], ["doctor"], ["check"], ["hook"]):
            self.assertIn("usage: charter git", self.cli(*args, "--help"))
        self.cli("hook", "unknown", rc=2)
        self.cli(rc=2)

    def test_hook_links_override_and_alternate_index(self):
        directory = self.base / "linked hooks"
        directory.mkdir()
        for name in ("pre-commit", "commit-msg", "pre-push"):
            (directory / name).symlink_to(HOOKS / name)
        self.env["HOOKS_DIR"] = str(directory)
        self.cli("install", ".")
        self.assertEqual(self.git(self.root, "config", "core.hooksPath"), str(directory))
        self.assertTrue(self.doctor()["repos"][0]["hooks_ok"])
        self.env["GIT_INDEX_FILE"] = str(self.base / "alternate index")
        (self.root / "bad.py").write_text("import tempfile as t\nt.mkstemp()\n")
        self.git(self.root, "add", "bad.py")
        self.cli(program=directory / "pre-commit", rc=1)
        self.cli("check")
        self.cli("origin", "local", program=directory / "pre-push")
        del self.env["GIT_INDEX_FILE"]
        self.cli(program=directory / "pre-commit")
        self.env["SCAN_RC"] = "1"
        self.cli("hook", "pre-commit", rc=1)

    def test_local_only_needs_no_forge_cli(self):
        for cli in ("gh", "glab"):
            (self.bin / cli).unlink()
        self.cli("install")
        self.assertEqual(set(self.doctor()["tools"]), {"git", "gitleaks"})
        self.git(self.root, "remote", "add", "origin", "git@gitlab.example.com:org/repo")
        self.assertFalse(self.doctor(1)["tools"]["glab"]["installed"])

    def test_explicit_targets_override_environment(self):
        for name in ("one", "two"):
            self.git(self.root, "init", "-q", name)
        self.env["CHARTER_REPOS"] = str(self.root)
        self.cli("install", "one", "--repo", "two")
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])
        for args in (("one", "two"), ("--repo", "one", "--repo", "two")):
            data = json.loads(self.cli("doctor", *args, "--json"))
            self.assertEqual([r["path"] for r in data["repos"]],
                             [str(self.root / name) for name in ("one", "two")])

    def test_environment_list_and_duplicates(self):
        for name in ("one", "two", "three", "four"):
            self.git(self.root, "init", "-q", name)
        self.env["CHARTER_REPOS"] = f"one{os.pathsep}two, three\nfour,./one"
        self.assertEqual(self.cli("install").count("OK:"), 4)
        self.assertEqual(len(json.loads(self.cli("doctor", "--json"))["repos"]), 4)
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])

    def test_default_from_subdirectory(self):
        del self.env["WORKSPACES_ROOT"]
        sub = self.root / "sub"
        sub.mkdir()
        self.cli("install", cwd=sub)
        self.assertEqual(json.loads(self.cli("doctor", "--json", cwd=sub))["repos"][0]["path"],
                         str(self.root))
        for command in ("install", "doctor"):
            self.cli(command, cwd=self.base, rc=1)

    def test_multiple_gitlab_hosts_and_redacted_failures(self):
        self.cli("install")
        for name, host in (("a", "gitlab.example.com"), ("b", "lab.example.org")):
            self.git(self.root, "remote", "add", name, f"https://sentinel@{host}/org/repo")
        repo = self.doctor()["repos"][0]
        self.assertEqual((self.base / "probes").read_text().splitlines(), repo["hosts"])
        self.assertTrue(repo["warnings"])
        self.stub("glab", 'echo "Logged in to gitlab.example.com as labuser"\necho sentinel >&2')
        self.assertFalse(self.doctor(1)["ok"])
        self.assertIn("FAIL", self.cli("doctor", rc=1))

    def test_override_still_checks_paths_and_propagates_scanner_exit(self):
        self.git(self.root, "symbolic-ref", "HEAD", "refs/heads/main")
        self.env.update(ALLOW_MAIN_COMMIT="1", SCAN_RC="7")
        (self.root / "bad.py").write_text("import tempfile as tf\ntf.mkstemp()\n")
        self.git(self.root, "add", "bad.py")
        self.cli("hook", "pre-commit", rc=1)
        self.git(self.root, "rm", "-q", "-f", "bad.py")
        self.cli("hook", "pre-commit", rc=7)

    def test_check_redacts_scanner_errors(self):
        self.stub("gitleaks", "echo sentinel >&2\nexit 1")
        self.assertIn("FAIL gitleaks", self.cli("check", rc=1))

    def test_pre_push_ranges_deletes_and_failures(self):
        self.stub("gitleaks", """
echo "$*" >> "$HOME/scans"
exit "$SCAN_RC"
""")
        self.git(self.root, "config", "user.name", "Tester")
        self.git(self.root, "config", "user.email", "test@example.org")
        self.git(self.root, "commit", "-q", "--allow-empty", "-m", "init")
        first = self.git(self.root, "rev-parse", "HEAD")
        self.git(self.root, "commit", "-q", "--allow-empty", "-m", "second")
        last = self.git(self.root, "rev-parse", "HEAD")
        zero = "0" * 40

        def push(*pairs, rc=0):
            data = "".join(f"refs/heads/a {local} refs/heads/a {remote}\n" for local, remote in pairs)
            proc = subprocess.run(
                ["/bin/sh", "-c", 'printf "%s" "$1" | "$2" origin local', "push", data, HOOKS / "pre-push"],
                cwd=self.root, stdin=subprocess.DEVNULL, env=self.env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, rc, proc)
            return proc.stderr

        push((zero, first), (last, first), (last, zero), (last, "1" * 40))
        log = self.base / "scans"
        self.assertEqual(log.read_text().splitlines(), [
            f"git --log-opts={rev} --redact --no-banner ." for rev in (first + ".." + last, last, last)])
        tree = self.git(self.root, "rev-parse", "HEAD^{tree}")
        self.assertIn("commit-backed", push((tree, zero), rc=1))
        self.env["SCAN_RC"] = "7"
        push((last, zero), (last, first), rc=7)
        self.assertEqual(len(log.read_text().splitlines()), 4)
        self.env["SCAN_RC"] = "0"
        folder = self.root / "sub"
        folder.mkdir()
        (folder / ".gitignore").write_text("hidden file\n")
        (folder / "hidden file").write_text("sample")
        self.git(self.root, "add", "-f", "sub")
        self.git(self.root, "commit", "-qm", "ignored")
        self.git(self.root, "rm", "-q", "sub/.gitignore")
        self.git(self.root, "commit", "-qm", "removed rule")
        head = self.git(self.root, "rev-parse", "HEAD")
        self.assertIn("sub/hidden file", push((head, last), rc=1))
        push((head, self.git(self.root, "rev-parse", "HEAD~1")))
        self.assertEqual(list((self.base / "tmp").iterdir()), [])


class WorktreeTests(GuardCase):
    def setUp(self):
        super().setUp()
        self.commit()
        self.cli("install", ".")

    def link(self, path):
        self.git(self.root, "worktree", "add", "-q", "-b", "topic", path)

    def summary(self, *labels, cwd=None, rc=0):
        text = self.cli("doctor", ".", cwd=cwd, rc=rc)
        for label in labels:
            self.assertIn(label, text)
        data = json.loads(self.cli("doctor", ".", "--json", cwd=cwd, rc=rc))
        self.assertEqual(data["ok"], rc == 0)
        return data["repos"][0]

    def test_local_changes_and_links(self):
        result = self.summary("branch=feature", "clean (0)", "no-upstream", "linked=0")
        self.assertEqual(result["branch"], "feature")
        self.assertFalse(result["dirty"])
        self.assertEqual(result["changes"], 0)
        self.assertEqual(result["linked_worktrees"], 0)
        for key in ("upstream", "ahead", "behind"):
            self.assertIsNone(result[key])
        linked = self.base / "outside"
        self.link(linked)
        self.git(linked, "switch", "--detach", "-q")
        (linked / "a").write_text("staged")
        self.git(linked, "add", "a")
        (linked / "a").write_text("unstaged too")
        (linked / "new").mkdir()
        for name in ("one", "two\nlines"):
            (linked / "new" / name).touch()
        result = self.summary("detached HEAD", "dirty (3)", "no-upstream", "linked=1", cwd=linked)
        self.assertIsNone(result["branch"])
        self.assertTrue(result["detached"])
        self.assertTrue(result["dirty"])
        self.assertEqual(result["changes"], 3)
        self.assertEqual(result["linked_worktrees"], 1)
        self.assertEqual(self.summary("linked=1")["linked_worktrees"], 1)

    def test_tracking_and_read_only(self):
        tracked = self.root / "tracked"
        tracked.write_text("unchanged")
        self.commit()
        self.git(self.root, "remote", "add", "origin", "../offline")
        upstream = "refs/remotes/origin/main"
        self.git(self.root, "update-ref", upstream, "HEAD")
        self.git(self.root, "branch", "--set-upstream-to=origin/main")
        self.commit()
        tracked.touch()
        os.utime(tracked, (1, 1))
        metadata = self.root / ".git"

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in metadata.rglob("*") if p.is_file()}

        before = snapshot()
        result = self.summary("clean (0)", "upstream=origin/main", "ahead=1", "behind=0")
        self.assertEqual(snapshot(), before)
        self.assertEqual(result["upstream"], "origin/main")
        self.assertEqual((result["ahead"], result["behind"]), (1, 0))
        self.git(self.root, "update-ref", upstream, "HEAD")
        self.git(self.root, "switch", "-q", "-c", "earlier", "HEAD^")
        self.git(self.root, "branch", "--set-upstream-to=origin/main")
        result = self.summary("ahead=0", "behind=1")
        self.assertEqual((result["ahead"], result["behind"]), (0, 1))
        self.git(self.root, "update-ref", "-d", upstream)
        result = self.summary("upstream=origin/main", "ahead=?", "behind=?")
        self.assertIsNone(result["ahead"])
        self.assertIsNone(result["behind"])

    def test_split_index_timestamp_is_preserved(self):
        self.git(self.root, "update-index", "--split-index")
        shared = next((self.root / ".git").glob("sharedindex.*"))
        os.utime(shared, (1, 1))
        before = shared.stat().st_mtime_ns
        data = self.doctor()["repos"][0]
        self.assertEqual(shared.stat().st_mtime_ns, before)
        self.assertIsNone(data["changes"])
        self.assertIn("status unavailable", self.cli("doctor", "."))
        self.assertEqual(shared.stat().st_mtime_ns, before)

    def test_status_failure_is_informational(self):
        (self.root / ".git/index").write_bytes(b"invalid")
        result = self.summary("status unavailable", "linked=0")
        self.assertIsNone(result["changes"])
        self.assertIsNone(result["dirty"])
        self.git(self.root, "config", "--unset", "core.hooksPath")
        self.assertFalse(self.summary("core.hooksPath FAIL", rc=1)["hooks_ok"])

    def test_system_temp_roots_without_disk_access(self):
        for root in (SYSTEM_TMP, "/private" + SYSTEM_TMP):
            for path in (Path(root), Path(root, "linked")):
                self.assertIn("FAIL", location_issue(path, self.root, None, False))
            self.assertIsNone(location_issue(Path(root + "-other"), self.root, None, False))

    def test_nested_checkout_fails_from_either_tree(self):
        nested = self.root / "deep/topic"
        self.link(nested)
        for cwd in (self.root, nested):
            self.assertIn("FAIL linked worktree", self.cli("check", cwd=cwd, rc=1))
            self.assertIn("inside", self.cli("doctor", ".", cwd=cwd, rc=1))
            self.cli("hook", "pre-commit", cwd=cwd, rc=1)
        self.scan_fixture()
        self.env["CHARTER_ALLOW_MISPLACED_WORKTREE"] = "1"
        self.assertIn("FAIL linked", self.cli("check", "--all", rc=1))

    def test_config_precedence_and_symlink_resolution(self):
        self.git(self.root, "config", "--global", "charter.worktreeRoot", "~/other")
        self.env["CHARTER_WORKTREE_ROOT"] = ""
        self.cli("check")  # No linked trees yet.
        root = self.base / "trees"
        self.link(root / self.root.name / "team/topic")
        self.assertIn("FAIL linked", self.cli("check", rc=1))
        self.git(self.root, "config", "charter.worktreeRoot", "$HOME/trees")
        self.cli("check")
        (self.base / "alias").symlink_to(root)
        self.env["CHARTER_WORKTREE_ROOT"] = "~/alias"
        self.doctor()
        self.env["CHARTER_WORKTREE_ROOT"] = "~/other"
        self.assertIn("FAIL linked", self.doctor(1)["repos"][0]["error"])

    def test_primary_subdirectory_is_not_a_linked_tree(self):
        folder = self.root / "subdir"
        folder.mkdir()
        self.env["CHARTER_WORKTREE_ROOT"] = "~/trees"
        self.cli("hook", "pre-commit", cwd=folder)
        self.cli("check", cwd=folder)

    def test_configured_layout_passes_by_default(self):
        self.env["CHARTER_WORKTREE_ROOT"] = "~/trees"
        linked = self.base / "trees" / self.root.name / "team/topic"
        self.link(linked)
        self.assertNotIn("WARN", self.cli("check", cwd=linked))
        self.assertFalse(self.doctor()["repos"][0]["warnings"])
        self.cli("hook", "pre-commit", cwd=linked)

    def test_missing_slug_fails_by_default(self):
        self.env["CHARTER_WORKTREE_ROOT"] = "~/trees"
        linked = self.base / "trees" / self.root.name
        self.link(linked)
        self.assertIn("FAIL linked", self.cli("check", rc=1))
        self.assertIn("FAIL linked", self.doctor(1)["repos"][0]["error"])

    def test_misplaced_checkout_requires_explicit_override(self):
        self.git(self.root, "config", "charter.worktreeRoot", "~/trees")
        linked = self.base / "tmp/topic"
        self.link(linked)
        expected = self.base / "trees" / self.root.name / "<slug>"
        override = "CHARTER_ALLOW_MISPLACED_WORKTREE"
        self.scan_fixture()
        for args in ((), ("--all",), ("--range", "HEAD..HEAD")):
            out = self.cli("check", *args, cwd=linked, rc=1)
            for fragment in ("FAIL linked", str(linked), str(expected), override + "=1"):
                self.assertIn(fragment, out)
        self.env[override] = "0"
        self.cli("check", rc=1)
        self.env[override] = "1"
        self.assertIn("WARN linked", self.cli("check"))
        self.assertIn(override + "=1", self.doctor()["repos"][0]["warnings"][0])
        for enabled in (True, False):
            if not enabled:
                del self.env[override]
            proc = subprocess.run([HOOKS / "pre-commit"], cwd=linked, env=self.env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0 if enabled else 1, proc)
            self.assertIn("WARN linked" if enabled else "FAIL linked", proc.stderr)
            self.assertIn(override + "=1", proc.stderr)


class MessageTests(GuardCase):
    def setUp(self):
        super().setUp()
        self.cli("install", ".")
        self.git(self.root, "config", "user.name", "Tester")
        self.git(self.root, "config", "user.email", "test@example.org")

    def message(self, text, rc=0):
        path = self.base / "commit message"
        path.write_text(text)
        proc = subprocess.run([GUARD, "git", "hook", "commit-msg", path], cwd=self.root, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(proc.returncode, rc, proc)
        return proc.stderr

    def test_install_and_doctor_require_executable_commit_msg(self):
        directory = self.base / "hooks"
        shutil.copytree(HOOKS, directory)
        (directory / "commit-msg").chmod(0o644)
        self.env["HOOKS_DIR"] = str(directory)
        self.git(self.root, "config", "core.hooksPath", directory)
        self.cli("install", ".", rc=1)
        self.assertFalse(self.doctor(1)["repos"][0]["hooks_ok"])

    def test_missing_message_and_override(self):
        for args in ([], ["missing"], ["."]):
            self.cli("hook", "commit-msg", *args, rc=1)
        self.env["ALLOW_COMMIT_MSG"] = "1"
        self.cli("hook", "commit-msg", "missing")

    def test_subject_boundaries_and_placeholders(self):
        for text in ("", " \n# comment\n", "fix: wip", "chore: tmp", " 123456789 ",
                     "fix(core)!: 123456789", "Work IN progress\u3002", "feat: quick fix!!!",
                     "cleanup...", "a" * 121):
            with self.subTest(text=text):
                self.assertIn("FAIL", self.message(text, 1))
        for text in ("fix(core): 1234567890", "Update cache keys", "a" * 72, "\u6587" * 72):
            self.assertEqual(self.message(text), "")
        for length in (73, 120):
            self.assertIn("WARN", self.message("a" * length))

    def test_real_commit_and_binary_file_threshold(self):
        def commit(*args, rc=0):
            proc = subprocess.run(["git", "commit", "-q", *args], cwd=self.root, env=self.env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(proc.returncode, rc, proc)
            return proc.stderr

        self.assertIn("FAIL commit-msg", commit("--allow-empty", "-m", "wip", rc=1))
        for i in range(5):
            (self.root / str(i)).write_bytes(b"\0binary")
            self.git(self.root, "add", str(i))
            if i == 3:
                self.message("Track binary samples")
        hint = commit("-m", "Track binary samples", rc=1)
        self.assertIn("blank line", hint)
        self.assertIn("ALLOW_COMMIT_MSG=1", hint)
        commit("-m", "Track binary samples", "-m", "Exercise the binary reader.")
        self.env["ALLOW_COMMIT_MSG"] = "1"
        commit("--allow-empty", "-m", "wip")

    def test_body_scissors_and_exemptions(self):
        sample = self.root / "data"
        sample.write_text("old\n" * 75)
        self.commit()
        sample.write_text("new\n" * 74)
        self.git(self.root, "add", "data")
        subject = "\n# comment\nReplace sample rows\n"
        self.message(subject)
        sample.write_text("new\n" * 75)
        self.git(self.root, "add", "data")
        for body in ("", "No separator", "\n# ignored\n  ",
                     "\n# ------------------------ >8 ------------------------\n+diff"):
            self.message(subject + body, 1)
        self.message(subject + "\n# ignored\nTest the new format.\n")
        for prefix in ("Merge ", "Revert ", "fixup!", "squash!", "amend!"):
            self.message("# comment\n\n" + prefix + "x")


class NoiseTests(GuardCase):
    def test_added_lines_only_in_hook_staged_and_range(self):
        sample = self.scan_fixture()
        sample.write_text("# Changelog\n// fixed in PR 123\n")
        self.commit()
        sample.write_text("# Changelog\n// updated on 2026-01-01\n")
        self.git(self.root, "add", "sample")
        proc = subprocess.run([HOOKS / "pre-commit"], cwd=self.root, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc)
        self.assertIn("WARN sample:2", proc.stderr)
        self.assertNotIn("version-noise", self.cli("check", "--all"))
        staged = self.cli("check")
        self.commit()
        for output in (staged, self.cli("check", "--range", "HEAD~1..HEAD")):
            self.assertIn("WARN sample:2", output)
            self.assertIn("updated on 2026-01-01", output)
            self.assertNotIn("Changelog", output)
            self.assertNotIn("PR 123", output)
        self.assertNotIn("version-noise", self.cli("check"))

    def test_warning_preserves_path_failures(self):
        (self.root / "source.sh").write_text(f"# Changelog\nout={SYSTEM_TMP}/file\n")
        self.git(self.root, "add", ".")
        report = json.loads(self.cli("check", "--json", rc=1))
        self.assertFalse(report["ok"])
        self.assertIn("WARN source.sh:1", str(report["messages"]))
        self.assertIn("default-tmp-path", str(report["messages"]))

    def test_patterns_and_near_misses(self):
        matches = ["## CHANGE LOG", "# Revision history", "### Release Notes", "# Version history",
                   "# \u53d8\u66f4\u5386\u53f2", "# \u7248\u672c\u6f14\u8fdb",
                   "# \u66f4\u65b0\u65e5\u5fd7", "# \u4fee\u6539\u8bb0\u5f55",
                   "v1 -> v2", "V1.0=>v2.1", "v2 \u2192 v3", "  # added by item #4",  # charter:allow
                   "// patched for issue 42", "/* Modified #33 */", "-- changed in PR5",
                   "; removed on 2024-01-01"]
        safe = ["v1/users", "Copyright 2026", "# TODO", "fixed by PR 22", "## Changelogs",
                "v1 -> value", "# added in 2026", "# added #1abc", "v1 -> v2 # charter:allow",
                "# Change log hook:allow-path"]
        (self.root / "notes.md").write_text("\n".join(matches + safe))
        self.git(self.root, "add", ".")
        out = self.cli("check")
        self.assertEqual(out.count("[version-noise]"), len(matches), out)
        for i in range(len(matches)):
            self.assertIn(f"WARN notes.md:{i + 1} ", out)

    def test_archive_and_manifest_exemptions(self):
        names = ("pyproject.toml package.json package-lock.json Cargo.toml Cargo.lock setup.cfg "
                 "setup.py go.mod go.sum pom.xml build.gradle build.gradle.kts composer.json "
                 "Gemfile Chart.yaml sample.gemspec CHANGELOG.md Changes.md history.md "
                 "RELEASE_NOTES.md Journal/file runs/file decisions/file")
        for name in names.split():
            path = self.root / "nested" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Release notes\n")
        self.git(self.root, "add", ".")
        self.assertNotIn("version-noise", self.cli("check"))


HOME_TMP = Path.home() / "tmp"
MAIN_BLOCK_MSG = "Direct commits to main are blocked. Use a feature branch."


def _make_home_tempdir() -> tempfile.TemporaryDirectory[str]:
    HOME_TMP.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="charter-test-", dir=str(HOME_TMP))


def isolated_env():
    return dict(PATH=os.environ["PATH"], HOME=str(Path.home()), TMPDIR=str(HOME_TMP),
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="",
                GIT_ALLOW_PROTOCOL="", PYTHONDONTWRITEBYTECODE="1")


def _git(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    run_env = isolated_env()
    if env:
        run_env.update(env)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=run_env, stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=check,
    )


def _init_repo(repo: Path, *, with_initial_commit: bool = True) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main", check=True)
    _git(repo, "config", "user.name", "Test User", check=True)
    _git(repo, "config", "user.email", "test@example.org", check=True)
    _git(repo, "config", "core.hooksPath", str(HOOKS), check=True)
    if with_initial_commit:
        (repo / "README.md").write_text("# init\n", encoding="utf-8")
        _git(repo, "add", "README.md", check=True)
        _git(repo, "commit", "-q", "--no-verify", "-m", "init", check=True)


class TempPolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = _make_home_tempdir()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        _init_repo(self.repo)
        _git(self.repo, "checkout", "-qb", "feature", check=True)

    def stage(self, name, content):
        (self.repo / name).write_text(content, encoding="utf-8")
        _git(self.repo, "add", name, check=True)

    def test_fallback_and_keyword_none(self):
        self.stage("incomplete.py", "TemporaryDirectory()\nif (\n")
        self.stage("unsafe.py", "import tempfile\ntempfile.mktemp(dir=None)\n"
                   "from tempfile import mktemp as create\ncreate(dir=None)\ncreate(dir=root)\n")
        proc = _git(self.repo, "commit", "-m", "unsafe defaults")
        self.assertIn("incomplete.py:1 [bare-temporary-directory]", proc.stderr)
        self.assertIn("unsafe.py:2 [bare-mktemp]", proc.stderr)
        self.assertIn("unsafe.py:4 [bare-mktemp]", proc.stderr)
        self.assertNotIn("unsafe.py:5 ", proc.stderr)

    def test_blocks_calls_using_index_and_correct_line_numbers(self):
        self.stage("test_app.py", (
            "import tempfile\n"
            "x = TemporaryDirectory()\n"
            "y = tempfile.TemporaryDirectory(prefix='dir=')\n"
            "z = tempfile.TemporaryDirectory(\n    prefix='x',\n)\n"
            "subprocess.run(['mktemp', '-d'])\n"
            "os.system('mktemp -d')\n"
            "tempfile.mktemp()\n"
            "p = re.compile('x'); t = TemporaryDirectory()\n"
        ))
        (self.repo / "test_app.py").write_text("pass\n")
        self.stage("run.sh", (
            "d=$(mktemp -d)\n"
            "mktemp -d # $HOME/tmp\n"
            'echo "$HOME/tmp"; mktemp -d\n'
            'TMPDIR="$HOME/tmp" mktemp -d && mktemp\n'
            'mktemp -d "$HOME/tmp-other/foo"\n'
            'mktemp > "$HOME/tmp/log"\n'
        ))
        proc = _git(self.repo, "commit", "-m", "unsafe")
        self.assertNotEqual(proc.returncode, 0)
        for n in (2, 3, 4, 10):
            self.assertIn(f"test_app.py:{n} [bare-temporary-directory]", proc.stderr)
        for n in (7, 8, 9):
            self.assertIn(f"test_app.py:{n} [bare-mktemp]", proc.stderr)
        for n in range(1, 7):
            self.assertIn(f"run.sh:{n} [bare-mktemp]", proc.stderr)
        self.assertIn("Path.home()", proc.stderr)
        self.assertIn("TMPDIR=", proc.stderr)

    def test_blocks_tempfile_import_forms_and_default_dirs(self):
        for api in ("TemporaryDirectory", "mkdtemp", "mkstemp", "NamedTemporaryFile", "SpooledTemporaryFile"):
            prefix = "'w+b', -1, None, None, " if api == "NamedTemporaryFile" else ""
            if api == "SpooledTemporaryFile":
                prefix = "0, 'w+b', -1, None, None, "
            self.stage(f"{api}.py", (
                "import tempfile\n"
                "import tempfile as tf\n"
                f"from tempfile import {api}, {api} as create\n"
                f"tempfile.{api}()\n"
                f"tf.{api}()\n"
                f"{api}()\n"
                "create()\n"
                f"{api}(dir=None)\n"
                f"create({prefix}None, None, None)\n"
                f"tf.{api}({prefix}None, root)\n"
                f"create({prefix}*args, None, root)\n"
                f"create({prefix}None, None, *args)\n"
            ))
        proc = _git(self.repo, "commit", "-m", "unsafe tempfile calls")
        self.assertNotEqual(proc.returncode, 0)
        for api in ("TemporaryDirectory", "mkdtemp", "mkstemp", "NamedTemporaryFile", "SpooledTemporaryFile"):
            for n in range(4, 13):
                with self.subTest(api=api, line=n):
                    self.assertRegex(proc.stderr, rf"{api}\.py:{n} \[bare-.*?\].*tempfile\.{api}\b")
        self.assertIn("dir=None", proc.stderr)
        self.assertIn("$HOME/tmp", proc.stderr)

    def test_allows_tempfile_dirs_and_unrelated_calls(self):
        self.stage("safe.py", (
            "import tempfile as tf\n"
            "from tempfile import NamedTemporaryFile as create\n"
            "root = Path.home() / 'tmp'\n"
            "tf.TemporaryDirectory(None, None, root)\n"
            "tf.mkdtemp(None, 'prefix', root)\n"
            "tf.mkstemp(None, None, root, True)\n"
            "create('w+b', -1, None, None, None, None, root)\n"
            "tf.SpooledTemporaryFile(0, 'w+b', -1, None, None, None, None, root)\n"
            "tf.SpooledTemporaryFile(dir=root)\n"
            "tf.TemporaryDirectory(dir=root)\n"
            "tf.mkdtemp(dir=os.path.expanduser('~/tmp'))\n"
            "tf.mkstemp(dir=Path.home() / 'tmp')\n"
            "create(dir=root)\n"
            "other.TemporaryDirectory()\nother.mkstemp()\nother.mkdtemp()\n"
            "other.NamedTemporaryFile()\n"
            "create()  # hook:allow-path\n"
            "# tf.mkdtemp()\nexample = 'tf.mkstemp()'\n"
            "pattern = re.compile(r'create()|tf.NamedTemporaryFile()')\n"
        ))
        self.stage("examples.md", "tempfile.mkstemp() tempfile.NamedTemporaryFile()\n")
        proc = _git(self.repo, "commit", "-m", "safe tempfile calls")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_tempfile_imports_stay_local(self):
        self.stage("local.py", (
            "import tempfile as tf\n"
            "def unsafe():\n"
            "    from tempfile import mkdtemp as create\n"
            "    create()\n"
            "def safe(tf, create):\n"
            "    tf.mkstemp()\n"
            "    create()\n"
            "def unrelated():\n"
            "    from other import TemporaryDirectory\n"
            "    TemporaryDirectory()\n"
        ))
        proc = _git(self.repo, "commit", "-m", "local imports")
        self.assertIn("local.py:4 [bare-mkdtemp]", proc.stderr)
        self.assertEqual(proc.stderr.count("local.py:"), 1, proc.stderr)

    def test_tempfile_alias_uses_unchanged_index_import(self):
        legacy = "from tempfile import mkstemp as create\ncreate()\n"
        self.stage("legacy.py", legacy)
        _git(self.repo, "commit", "-qm", "legacy", "--no-verify", check=True)
        self.stage("legacy.py", legacy + "create(dir=None)\n")
        (self.repo / "legacy.py").write_text("pass\n")
        proc = _git(self.repo, "commit", "-m", "unsafe alias")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("legacy.py:2 ", proc.stderr)
        self.assertIn("legacy.py:3 [bare-mkstemp]", proc.stderr)

    def test_blocks_writes_and_preserves_regex_neighbors(self):
        self.stage("run.sh", (
            f"echo hi >{SYSTEM_TMP}/o\nx >>{SYSTEM_TMP}/log\ntee {SYSTEM_TMP}/file\nmkdir -p {SYSTEM_TMP}/x\n"
            f"touch {SYSTEM_TMP}/y\ncp src {SYSTEM_TMP}/a\nmv src {SYSTEM_TMP}/b\n"
        ))
        self.stage("out.py", (
            f"open('{SYSTEM_TMP}/x', 'w')\nPath('{SYSTEM_TMP}/y').write_text('a')\n"
            f"p = re.compile('x'); Path('{SYSTEM_TMP}/z').write_bytes(b'b')\n"
            f"Path(r'{SYSTEM_TMP}/$log').write_text('x')\n"
        ))
        proc = _git(self.repo, "commit", "-m", "writes")
        self.assertNotEqual(proc.returncode, 0)
        for name, count in (("run.sh", 7), ("out.py", 4)):
            for n in range(1, count + 1):
                self.assertIn(f"{name}:{n} [default-tmp-path]", proc.stderr)

    def test_allows_explicit_paths_comments_patterns_docs_and_binary(self):
        self.stage("safe.py", (
            "with tempfile.TemporaryDirectory(\n    dir=Path.home() / 'tmp',\n) as d: pass\n"
            "t = TemporaryDirectory(dir=root)\n"
            f"p = re.compile(r'{SYSTEM_TMP}/|TemporaryDirectory()|mktemp')\n"
            f"RULES = [r'{SYSTEM_TMP}/foo', r'mktemp']\n"
            f"p = re.compile(\n    r'{SYSTEM_TMP}/foo'\n)\n"
            f"TMP_PATTERNS = {{\n    'rule': r'{SYSTEM_TMP}/bar',\n}}\n"
            "subprocess.run(['mktemp', '-d', str(Path.home() / 'tmp' / 'x.XXXXXX')])\n"
            "subprocess.run(['mktemp'], env={'TMPDIR': str(Path.home() / 'tmp')})\n"
            "tempfile.mktemp(dir=root)\n"
        ))
        self.stage("safe.sh", (
            'd=$(TMPDIR="$HOME/tmp" mktemp -d)\n'
            "TMPDIR='~/tmp' mktemp\n"
            'mktemp -d "${HOME}/tmp/d.XXXXXX"\n'
            'mktemp ~/tmp/x.XXXXXX\nmktemp -p $HOME/tmp\n'
            "echo mktemp\n"
        ))
        example = f"TemporaryDirectory() mktemp >{SYSTEM_TMP}/file\n"
        self.stage("notes.md", example)
        self.stage("comments.js", "".join(prefix + example for prefix in ("# ", "// ", "* ")))
        self.stage("data.bin", "\0" + example)
        proc = _git(self.repo, "commit", "-m", "Allow explicit temporary directories", "-m", "Cover safe calls, docs and binary data.")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_only_added_calls_use_unchanged_keyword_context(self):
        self.stage("legacy.py", "TemporaryDirectory()\nt = Other(\n    dir=root,\n)\n")
        _git(self.repo, "commit", "-qm", "legacy", "--no-verify", check=True)
        self.stage("legacy.py", "TemporaryDirectory()\nt = TemporaryDirectory(\n    dir=root,\n)\n")
        _git(self.repo, "commit", "-qm", "safe change", check=True)
        _git(self.repo, "rm", "-q", "legacy.py", check=True)
        _git(self.repo, "commit", "-qm", "Delete legacy fixture", check=True)

    def test_ignored_history_creates_and_cleans_home_tmp(self):
        home = self.repo.parent / "home"
        home.mkdir()
        self.stage(".gitignore", "README.md\n")
        _git(self.repo, "commit", "-qm", "Ignore tracked documentation", check=True)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "src/agent_charter/workflow/git/history.py"), "HEAD"],
            cwd=self.repo, stdin=subprocess.DEVNULL, env=dict(isolated_env(), HOME=str(home)), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("README.md", proc.stderr)
        self.assertEqual(list((home / "tmp").iterdir()), [])


class PreCommitMainBranchGateTests(unittest.TestCase):
    def test_blocks_direct_commit_on_main(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "app.py", check=True)

            proc = _git(repo, "commit", "-m", "direct commit on main")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(MAIN_BLOCK_MSG, proc.stderr)

    def test_blocks_direct_commit_on_unborn_main(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo, with_initial_commit=False)
            (repo / "README.md").write_text("# hello\n", encoding="utf-8")
            _git(repo, "add", "README.md", check=True)

            proc = _git(repo, "commit", "-m", "initial commit on unborn main")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(MAIN_BLOCK_MSG, proc.stderr)

    def test_allows_main_commit_when_env_override_enabled(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "app.py", check=True)

            proc = _git(repo, "commit", "-m", "controlled commit", env={"ALLOW_MAIN_COMMIT": "1"})
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_allows_commit_on_feature_branch_and_detached_head(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/demo", check=True)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "app.py", check=True)

            proc = _git(repo, "commit", "-m", "commit on feature branch")
            self.assertEqual(proc.returncode, 0, proc.stderr)

            _git(repo, "checkout", "-q", "--detach", "HEAD", check=True)
            (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "app.py", check=True)

            proc = _git(repo, "commit", "-m", "commit on detached HEAD")
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_allows_merge_commit_on_main_and_in_linked_worktree(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)

            # 1. Normal merge commit on main in primary repo (MERGE_HEAD present)
            _git(repo, "checkout", "-q", "-b", "feat/merge-primary", check=True)
            (repo / "feature.py").write_text("value = 1\n", encoding="utf-8")
            _git(repo, "add", "feature.py", check=True)
            _git(repo, "commit", "-q", "-m", "feature commit", check=True)

            _git(repo, "checkout", "-q", "main", check=True)
            _git(repo, "merge", "--no-ff", "--no-commit", "feat/merge-primary", check=True)
            proc = _git(repo, "commit", "-m", "merge feat/merge-primary into main")
            self.assertEqual(proc.returncode, 0, proc.stderr)

            # 2. Merge commit on main inside a linked worktree where .git is a file
            _git(repo, "checkout", "-q", "-b", "feat/merge-wt", check=True)
            (repo / "wt_feature.py").write_text("value = 2\n", encoding="utf-8")
            _git(repo, "add", "wt_feature.py", check=True)
            _git(repo, "commit", "-q", "-m", "wt feature commit", check=True)

            # Exercise the location gate independently of any developer's configured root.
            trees = Path(tmp) / "trees"
            _git(repo, "config", "charter.worktreeRoot", str(trees), check=True)
            wt_main = trees / repo.name / "wt-main"
            _git(repo, "worktree", "add", "-q", str(wt_main), "main", check=True)
            self.assertTrue((wt_main / ".git").is_file())

            # Direct commit on main in linked worktree is still blocked
            (wt_main / "direct.py").write_text("bad = True\n", encoding="utf-8")
            _git(wt_main, "add", "direct.py", check=True)
            blocked = _git(wt_main, "commit", "-m", "direct commit in wt main")
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn(MAIN_BLOCK_MSG, blocked.stderr)
            _git(wt_main, "reset", "-q", "HEAD", "--", "direct.py", check=True)
            (wt_main / "direct.py").unlink()

            # Real merge commit in linked worktree is allowed via git rev-parse --git-path MERGE_HEAD
            _git(wt_main, "merge", "--no-ff", "--no-commit", "feat/merge-wt", check=True)
            merged = _git(wt_main, "commit", "-m", "merge feat/merge-wt in linked worktree")
            self.assertEqual(merged.returncode, 0, merged.stderr)


class PreCommitStagedPathGateTests(unittest.TestCase):
    def test_blocks_hardcoded_personal_user_path_in_code_and_docs(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/paths", check=True)

            (repo / "cfg.py").write_text('DATA_DIR = "/Use\x72s/developer/work"\n', encoding="utf-8")  # hook:allow-path
            _git(repo, "add", "cfg.py", check=True)
            proc = _git(repo, "commit", "-m", "add hardcoded user path")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("cfg.py", proc.stderr)
            self.assertIn("hardcoded-user-path", proc.stderr)

            _git(repo, "reset", "-q", "HEAD", "--", "cfg.py", check=True)
            (repo / "cfg.py").unlink()

            (repo / "notes.md").write_text("see /Use\x72s/developer/local-notes.md\n", encoding="utf-8")  # hook:allow-path
            _git(repo, "add", "notes.md", check=True)
            proc = _git(repo, "commit", "-m", "add hardcoded user path in markdown")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("notes.md", proc.stderr)
            self.assertIn("hardcoded-user-path", proc.stderr)

    def test_blocks_default_tmp_path_in_code(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/tmp", check=True)

            (repo / "run.sh").write_text(
                f'OUT="{SYSTEM_TMP}/run.log"\nTMPDIR={SYSTEM_TMP}\nMIXED="~/tmp/ok {SYSTEM_TMP}/bad"\n',
                encoding="utf-8",
            )
            _git(repo, "add", "run.sh", check=True)
            proc = _git(repo, "commit", "-m", "add default tmp write")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("run.sh:1 [default-tmp-path]", proc.stderr)
            self.assertIn("run.sh:2 [default-tmp-path]", proc.stderr)
            self.assertIn("run.sh:3 [default-tmp-path]", proc.stderr)
            self.assertIn("~/tmp", proc.stderr)

    def test_allows_safe_paths_placeholders_docs_exemptions_and_deletions(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/safe", check=True)

            # Seed a pre-existing violation (bypassing hook) to verify deleting it is allowed
            legacy = repo / "legacy.sh"
            legacy.write_text(
                f'OLD_A="/Use\x72s/developer/old"\nOLD_B="{SYSTEM_TMP}/old.log"\n',  # hook:allow-path
                encoding="utf-8",
            )
            _git(repo, "add", "legacy.sh", check=True)
            _git(repo, "commit", "-q", "--no-verify", "-m", "seed legacy", check=True)

            # Replace violating lines with compliant paths
            legacy.write_text(
                "\n".join(
                    [
                        'A="~/tmp/run.log"',
                        'B="$HOME/tmp/run.log"',
                        'C="${HOME}/tmp/run.log"',
                        'D="/var/tmp/system.log"',
                        'E="./tmp/local.log"',
                        'F="/Use\x72s/<username>/workspace"',
                        'G="/Use\x72s/example/workspace"',
                        'H="/Use\x72s/alice/workspace"',
                        'I="/Use\x72s/bob/workspace"',
                        'J="/Use\x72s/user/workspace"',
                        'K="/Use\x72s/yourname/workspace"',
                        f'REMOTE="{SYSTEM_TMP}/cluster_bin"  # hook:allow-path',
                        'FIXTURE="/Use\x72s/developer/mock"  # hook:allow-path',  # hook:allow-path
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            (repo / "docs.md").write_text(
                f"Use `~/tmp` for files such as `/Use\x72s/<username>/project`.\n",  # hook:allow-path
                encoding="utf-8",
            )
            _git(repo, "add", "legacy.sh", "docs.md", check=True)

            proc = _git(repo, "commit", "-m", "replace violations with compliant paths and docs")
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_real_scanner_distinguishes_worktree_range_and_history(self):
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            sample = repo / "sample.env"
            marker = "ghp_" + "A1b2C3d4E5f6" * 3

            def check(*args, rc=1):
                result = subprocess.run([GUARD, "git", "check", *args], cwd=repo, env=isolated_env(), stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, rc, result)
                self.assertNotIn(marker, result.stdout + result.stderr)
                return result.stdout

            sample.write_text(f"GITHUB_TOKEN={marker}\n")
            self.assertIn("FAIL gitleaks (working tree)", check("--all"))
            _git(repo, "add", "sample.env", check=True)
            _git(repo, "commit", "--no-verify", "-qm", "fixture", check=True)
            sample.unlink()
            _git(repo, "commit", "--no-verify", "-qam", "remove fixture", check=True)
            self.assertIn("FAIL gitleaks (history)", check("--all"))
            self.assertIn("FAIL gitleaks (range)", check("--range", "HEAD~2..HEAD"))
            check("--range", "HEAD~1..HEAD", rc=0)

    def test_preserves_gitleaks_secret_detection(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/secret", check=True)

            fake_token = "ghp_" + "A1b2C3d4E5f6" * 3
            (repo / "secret.env").write_text(f"GITHUB_TOKEN={fake_token}\n", encoding="utf-8")
            _git(repo, "add", "secret.env", check=True)

            proc = _git(repo, "commit", "-m", "commit fake secret")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("leaks found", (proc.stdout + proc.stderr).lower())

    def test_scans_lines_after_plus_plus_content_collision(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/collision", check=True)

            (repo / "collision.sh").write_text(
                "\n".join(
                    [
                        "++ harmless directive",
                        f'SAFE="{SYSTEM_TMP}/after-collision"',
                        '++ /Use\x72s/developer/in-plus-plus',  # hook:allow-path
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            _git(repo, "add", "collision.sh", check=True)

            proc = _git(repo, "commit", "-m", "add plus-plus content before violation")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("collision.sh:2 [default-tmp-path]", proc.stderr)
            self.assertIn("collision.sh:3 [hardcoded-user-path]", proc.stderr)

    def test_handles_markdown_filename_with_spaces(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/space-md", check=True)

            doc = repo / "docs" / "my notes.md"
            doc.parent.mkdir(parents=True, exist_ok=True)
            doc.write_text(f"Example path `{SYSTEM_TMP}/example.log`.\n", encoding="utf-8")
            _git(repo, "add", "docs/my notes.md", check=True)

            ok_proc = _git(repo, "commit", "-m", "allow tmp mention in spaced markdown")
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)

            doc.write_text(
                f"Example path `{SYSTEM_TMP}/example.log`.\nLocal path /Use\x72s/developer/secret.md\n",  # hook:allow-path
                encoding="utf-8",
            )
            _git(repo, "add", "docs/my notes.md", check=True)

            blocked = _git(repo, "commit", "-m", "block personal path in spaced markdown")
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("docs/my notes.md:2 [hardcoded-user-path]", blocked.stderr)
            self.assertNotIn("docs/my notes.md\t", blocked.stderr)

    def test_allows_macos_users_shared_in_code_and_docs(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/users-shared", check=True)

            (repo / "shared.py").write_text('CACHE_DIR = "/Use\x72s/Shared/app-cache"\n', encoding="utf-8")
            (repo / "shared.md").write_text("Shared files are in `/Use\x72s/Shared/docs`.\n", encoding="utf-8")
            _git(repo, "add", "shared.py", "shared.md", check=True)

            proc = _git(repo, "commit", "-m", "allow /Use\x72s/Shared in code and docs")
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_blocks_shell_default_tmp_and_allows_non_root_tmp_forms(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/shell-default-tmp", check=True)

            (repo / "defaults.sh").write_text(
                "\n".join(
                    [
                        f'A="${{TMPDIR:-{SYSTEM_TMP}}}"',
                        f'B="${{TMPDIR:-{SYSTEM_TMP}/sub}}"',
                        f'C="${{TMPDIR-{SYSTEM_TMP}}}"',
                        f'D="${{TMPDIR:={SYSTEM_TMP}}}"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            _git(repo, "add", "defaults.sh", check=True)

            blocked = _git(repo, "commit", "-m", "block shell default tmp expansions")
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("defaults.sh:1 [default-tmp-path]", blocked.stderr)
            self.assertIn("defaults.sh:2 [default-tmp-path]", blocked.stderr)
            self.assertIn("defaults.sh:3 [default-tmp-path]", blocked.stderr)
            self.assertIn("defaults.sh:4 [default-tmp-path]", blocked.stderr)

            _git(repo, "reset", "-q", "HEAD", "--", "defaults.sh", check=True)
            (repo / "defaults.sh").unlink()

            (repo / "safe.sh").write_text(
                "\n".join(
                    [
                        'A="~/tmp/run.log"',
                        'B="$HOME/tmp/run.log"',
                        'C="${HOME}/tmp/run.log"',
                        'D="/var/tmp/system.log"',
                        'E="./tmp/local.log"',
                        'F="foo-bar/tmp/local.log"',
                        'G="foo-/tmp/local.log"',
                        'H="http://tmp/resource"',
                        'I="https://example.com/tmp/resource"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            _git(repo, "add", "safe.sh", check=True)

            allowed = _git(repo, "commit", "-m", "allow non-root and URL tmp forms")
            self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_blocks_typechange_between_regular_file_and_symlink(self) -> None:
        with _make_home_tempdir() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            _git(repo, "checkout", "-q", "-b", "feat/typechange", check=True)

            to_link = repo / "swap_to_link.txt"
            to_link.write_text("ok\n", encoding="utf-8")
            to_file = repo / "swap_to_file.txt"
            os.symlink("local-target", to_file)
            _git(repo, "add", "swap_to_link.txt", "swap_to_file.txt", check=True)
            _git(repo, "commit", "-q", "--no-verify", "-m", "seed typechange fixtures", check=True)

            # Regular file -> symlink pointing to default temp dir
            to_link.unlink()
            os.symlink(f"{SYSTEM_TMP}/evil-target", to_link)
            _git(repo, "add", "swap_to_link.txt", check=True)
            blocked_link = _git(repo, "commit", "-m", "typechange file to tmp symlink")
            self.assertNotEqual(blocked_link.returncode, 0)
            self.assertIn("swap_to_link.txt:1 [default-tmp-path]", blocked_link.stderr)

            _git(repo, "checkout", "-q", "HEAD", "--", "swap_to_link.txt", check=True)

            # Symlink -> regular file containing default temp dir
            to_file.unlink()
            to_file.write_text(f'TARGET="{SYSTEM_TMP}/evil-file"\n', encoding="utf-8")
            _git(repo, "add", "swap_to_file.txt", check=True)
            blocked_file = _git(repo, "commit", "-m", "typechange symlink to file with tmp")
            self.assertNotEqual(blocked_file.returncode, 0)
            self.assertIn("swap_to_file.txt:1 [default-tmp-path]", blocked_file.stderr)


if __name__ == "__main__":
    unittest.main()
