#!/usr/bin/env python3
"""agent-relay リポジトリ専用の別案件情報混入ガード（bin/relay-repo-guard・.githooks）のテスト。"""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
GUARD_BIN = ROOT / "bin" / "relay-repo-guard"
HOOKS_DIR = ROOT / ".githooks"

_loader = importlib.machinery.SourceFileLoader("relay_repo_guard", str(GUARD_BIN))
_spec = importlib.util.spec_from_loader("relay_repo_guard", _loader)
guard = importlib.util.module_from_spec(_spec)
_loader.exec_module(guard)


def _run_git(cwd, *args, env=None):
    merged = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    if env:
        merged.update(env)
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=merged,
    )


class RepoGuardTests(unittest.TestCase):
    def _make_home(self, base):
        home = base / "relay-home"
        # 自案件（agent-relay）
        self_proj = home / "agent-relay"
        self_proj.mkdir(parents=True)
        (self_proj / "config").write_text('REPO="/tmp/agent-relay"\n', encoding="utf-8")
        (self_proj / "queue.md").write_text("次の番号：Q120\n\n## 次にやる\n", encoding="utf-8")

        # 任意の別案件1（親組織フォルダ名＋リポ名も取得される）
        ext1 = home / "clientalpha"
        ext1.mkdir(parents=True)
        (ext1 / "config").write_text('REPO="/tmp/acmeorg/acme-payroll-web"\nMODEL=sonnet\n', encoding="utf-8")

        # 任意の別案件2（source.path 経由）
        ext2 = home / "ledgerops"
        ext2.mkdir(parents=True)
        (ext2 / "config").write_text('REPO=$(<"$HOME/.agent-relay/' + 'ledgerops/source.path")\n', encoding="utf-8")
        (ext2 / "source.path").write_text("/tmp/finorg/ledger-core\n", encoding="utf-8")

        # ローカル拒否リスト・許可リスト
        (home / ".repo-guard-deny").write_text(
            "# 終了済み案件\n\noldclientapp\nSecretCodename\n",
            encoding="utf-8",
        )
        (home / ".repo-guard-allow").write_text(
            "# 明示許可語\nallowedcompanion\n",
            encoding="utf-8",
        )
        return home

    def test_discover_external_terms_dynamically(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            # ワークスペース構造：Work/myorg/agent-relay と Work/othercorp/billing-api
            self_repo = base / "Work" / "myorg" / "agent-relay"
            self_repo.mkdir(parents=True)
            other_repo = base / "Work" / "othercorp" / "billing-api"
            (other_repo / ".git").mkdir(parents=True)
            # 許可リストに入れたリポ名は除外される
            allowed_repo = base / "Work" / "othercorp" / "allowedcompanion"
            (allowed_repo / ".git").mkdir(parents=True)
            # 追加スキャン対象フォルダ
            extra_scan = base / "extra-clients"
            (extra_scan / "secretproj" / ".git").mkdir(parents=True)
            (home / ".repo-guard-scan-dirs").write_text(f"{extra_scan}\n", encoding="utf-8")

            terms = dict(guard.discover_external_terms(str(home), str(self_repo), include_os_user=False))
            self.assertIn("clientalpha", terms)
            self.assertIn("acme-payroll-web", terms)
            self.assertIn("acmeorg", terms)
            self.assertIn("ledgerops", terms)
            self.assertIn("ledger-core", terms)
            self.assertIn("finorg", terms)
            self.assertIn("othercorp", terms)
            self.assertIn("billing-api", terms)
            self.assertIn("secretproj", terms)
            self.assertIn("oldclientapp", terms)
            self.assertIn("SecretCodename", terms)
            # 自案件名・自分の親フォルダ名・明示許可語は含まれない
            self.assertNotIn("agent-relay", terms)
            self.assertNotIn("myorg", terms)
            self.assertNotIn("allowedcompanion", terms)

    def test_commit_msg_blocks_external_terms_paths_and_high_q(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            self_repo = base / "agent-relay"
            self_repo.mkdir()
            terms = guard.discover_external_terms(str(home), str(self_repo), include_os_user=False)
            max_q = guard.detect_self_max_q(str(home), str(self_repo))
            self.assertEqual(max_q, 300)

            bad_cases = [
                "clientalpha の不具合を再現して修正",
                "acme-payroll-web のビルド設定に合わせる",
                "acmeorg の社内環境向け修正",
                "ledger-core で観測したログを反映",
                "oldclientapp の運用メモを追記",
                "SecretCodename 向け調整",
                "Q118 修正（" + "/Users/" + "jdoe/repo のパス対応）",
                "参照先を " + "~/Work/" + "corp/app に変更",
                "~/.agent-relay/" + "anynewproj/dashboard.html を更新",
                "実運用の Q1578 の事故を再現テスト化",
            ]
            for msg in bad_cases:
                lines = guard.strip_commit_comments(msg)
                v = guard.check_text_lines(lines, terms, "agent-relay", max_q=max_q)
                self.assertTrue(v, f"should block: {msg}")

    def test_commit_msg_allows_clean_agent_relay_development(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            self_repo = base / "agent-relay"
            self_repo.mkdir()
            terms = guard.discover_external_terms(str(home), str(self_repo), include_os_user=False)
            max_q = guard.detect_self_max_q(str(home), str(self_repo))

            good_cases = [
                "Q118 ダッシュボードにリレー循環 favicon を追加",
                "実運用の履歴で同じ lint が2回走る問題を防ぐ\n\n~/.agent-relay/<案件>/dashboard.html と ~/.agent-relay/demo で確認。\n# clientalpha を含むコメント行は無視される\nCo-Authored-By: Claude <noreply@anthropic.com>",
                "agent-relay 自身の ~/.agent-relay/agent-relay/config 読み込みを整理",
                "/path/to/repo と /Users/example/demo をドキュメント例示に使用",
            ]
            for msg in good_cases:
                lines = guard.strip_commit_comments(msg)
                v = guard.check_text_lines(lines, terms, "agent-relay", max_q=max_q)
                self.assertEqual(v, [], f"should allow: {msg} -> {v}")

    def test_worktree_resolves_primary_repo_root(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            repo = base / "agent-relay"
            repo.mkdir()
            self.assertEqual(_run_git(repo, "init", "-q", "-b", "main").returncode, 0)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            self.assertEqual(_run_git(repo, "add", "README.md").returncode, 0)
            self.assertEqual(_run_git(repo, "commit", "-m", "init").returncode, 0)

            wt = base / "worktrees" / "1"
            self.assertEqual(_run_git(repo, "worktree", "add", "-q", "-b", "relay/lane1", str(wt)).returncode, 0)
            wt_root, primary_root = guard.repo_roots_of(str(wt))
            self.assertEqual(os.path.basename(wt_root), "1")
            self.assertEqual(os.path.basename(primary_root), "agent-relay")

    def test_end_to_end_git_hooks_commit_and_pre_push_and_check_range(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            bare = base / "origin.git"
            bare.mkdir()
            self.assertEqual(_run_git(bare, "init", "--bare", "-q").returncode, 0)

            repo = base / "agent-relay"
            repo.mkdir()
            self.assertEqual(_run_git(repo, "init", "-q", "-b", "main").returncode, 0)
            self.assertEqual(_run_git(repo, "remote", "add", "origin", str(bare)).returncode, 0)
            (repo / "bin").mkdir()
            shutil.copy2(str(GUARD_BIN), str(repo / "bin" / "relay-repo-guard"))
            self.assertEqual(_run_git(repo, "config", "core.hooksPath", str(HOOKS_DIR)).returncode, 0)

            hook_env = {"AGENT_RELAY_HOME": str(home), "CI": "1"}

            # 0) ガード導入前の過去コミット相当（高番号 Q だけは初期 push で許容されること）
            (repo / "legacy.txt").write_text("legacy\n", encoding="utf-8")
            self.assertEqual(_run_git(repo, "add", "legacy.txt").returncode, 0)
            self.assertEqual(_run_git(repo, "commit", "--no-verify", "-m", "過去ログ Q1578 の模擬").returncode, 0)
            r_init_push = _run_git(repo, "push", "-u", "origin", "main", env=hook_env)
            self.assertEqual(r_init_push.returncode, 0, r_init_push.stderr)

            # 1) ガードをコミットして以降の基準を作る
            self.assertEqual(_run_git(repo, "add", "bin/relay-repo-guard").returncode, 0)
            self.assertEqual(_run_git(repo, "commit", "-m", "ガード追加", env=hook_env).returncode, 0)
            self.assertEqual(_run_git(repo, "push", "origin", "main", env=hook_env).returncode, 0)

            # 2) ステージ差分に任意別案件名 → pre-commit が拒否
            (repo / "note.md").write_text("clientalpha のメモ\n", encoding="utf-8")
            self.assertEqual(_run_git(repo, "add", "note.md").returncode, 0)
            r_bad_diff = _run_git(repo, "commit", "-m", "通常メッセージ", env=hook_env)
            self.assertNotEqual(r_bad_diff.returncode, 0)
            self.assertIn("relay-repo-guard", r_bad_diff.stderr)

            # 3) コミットメッセージに別案件名 → commit-msg が拒否
            (repo / "note.md").write_text("汎用サンプル demo のメモ（Q900 テスト用番号はコード内なら許可）\n", encoding="utf-8")
            self.assertEqual(_run_git(repo, "add", "note.md").returncode, 0)
            r_bad_msg = _run_git(repo, "commit", "-m", "ledgerops の修正", env=hook_env)
            self.assertNotEqual(r_bad_msg.returncode, 0)
            self.assertIn("relay-repo-guard", r_bad_msg.stderr)

            # 4) --no-verify で無理やり高番号 Q をコミットしても check-range と pre-push が止める
            self.assertEqual(_run_git(repo, "commit", "--no-verify", "-m", "Q1578 の話").returncode, 0)
            r_range = subprocess.run(
                [sys.executable, str(GUARD_BIN), "check-range", "origin/main..HEAD", "--home", str(home), "--no-os-user"],
                cwd=repo,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_range.returncode, 0)
            self.assertIn("Q1578", r_range.stderr)

            r_bad_push = _run_git(repo, "push", "origin", "main", env=hook_env)
            self.assertNotEqual(r_bad_push.returncode, 0)
            self.assertIn("relay-repo-guard", r_bad_push.stderr)

            # 5) メッセージをクリーンに修正すれば check-range も pre-push も通過
            self.assertEqual(_run_git(repo, "commit", "--amend", "-m", "Q121 汎用サンプルのメモを追加", env=hook_env).returncode, 0)
            r_ok_push = _run_git(repo, "push", "origin", "main", env=hook_env)
            self.assertEqual(r_ok_push.returncode, 0, r_ok_push.stderr)


if __name__ == "__main__":
    unittest.main()
