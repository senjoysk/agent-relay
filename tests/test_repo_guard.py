#!/usr/bin/env python3
"""agent-relay リポジトリ専用の別案件情報混入ガード（bin/relay-repo-guard・.githooks）のテスト。"""
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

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

        # 任意の別案件1
        ext1 = home / "clientalpha"
        ext1.mkdir(parents=True)
        (ext1 / "config").write_text('REPO="/tmp/acme/acme-payroll-web"\nMODEL=sonnet\n', encoding="utf-8")

        # 任意の別案件2（シェル展開を含む REPO は安全に無視され、案件名だけ拾われる）
        ext2 = home / "ledgerops"
        ext2.mkdir(parents=True)
        (ext2 / "config").write_text('REPO="$HOME/work/dynamic"\n', encoding="utf-8")

        # ローカル拒否リスト（終了済み案件・固有名）
        (home / ".repo-guard-deny").write_text(
            "# 終了済み案件\n\noldclientapp\nSecretCodename\n",
            encoding="utf-8",
        )
        return home

    def test_discover_external_terms_dynamically(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            self_repo = base / "agent-relay"
            self_repo.mkdir()

            terms = dict(guard.discover_external_terms(str(home), str(self_repo)))
            self.assertIn("clientalpha", terms)
            self.assertIn("acme-payroll-web", terms)
            self.assertIn("ledgerops", terms)
            self.assertIn("oldclientapp", terms)
            self.assertIn("SecretCodename", terms)
            # 自案件名は含まれない
            self.assertNotIn("agent-relay", terms)

    def test_commit_msg_blocks_external_terms_paths_and_high_q(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            self_repo = base / "agent-relay"
            self_repo.mkdir()
            terms = guard.discover_external_terms(str(home), str(self_repo))
            max_q = guard.detect_self_max_q(str(home), str(self_repo))
            self.assertEqual(max_q, 300)

            bad_cases = [
                "clientalpha の不具合を再現して修正",
                "acme-payroll-web のビルド設定に合わせる",
                "ledgerops で観測したログを反映",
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
            terms = guard.discover_external_terms(str(home), str(self_repo))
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

    def test_end_to_end_git_hooks_block_and_allow(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            repo = base / "agent-relay"
            repo.mkdir()
            self.assertEqual(_run_git(repo, "init", "-q", "-b", "main").returncode, 0)
            # bin/relay-repo-guard をテスト用リポへリンクし、実物の .githooks を設定
            (repo / "bin").mkdir()
            os.symlink(str(GUARD_BIN), str(repo / "bin" / "relay-repo-guard"))
            self.assertEqual(_run_git(repo, "config", "core.hooksPath", str(HOOKS_DIR)).returncode, 0)

            hook_env = {"AGENT_RELAY_HOME": str(home)}

            # 1) ステージ差分に任意別案件名 → pre-commit が拒否
            (repo / "note.md").write_text("clientalpha のメモ\n", encoding="utf-8")
            self.assertEqual(_run_git(repo, "add", "note.md").returncode, 0)
            r_bad_diff = _run_git(repo, "commit", "-m", "通常メッセージ", env=hook_env)
            self.assertNotEqual(r_bad_diff.returncode, 0)
            self.assertIn("relay-repo-guard", r_bad_diff.stderr)

            # 2) ファイル内容を一般化しても、コミットメッセージに別案件名 → commit-msg が拒否
            (repo / "note.md").write_text("汎用サンプル demo のメモ（Q900 テスト用番号はコード内なら許可）\n", encoding="utf-8")
            self.assertEqual(_run_git(repo, "add", "note.md").returncode, 0)
            r_bad_msg = _run_git(repo, "commit", "-m", "ledgerops の修正", env=hook_env)
            self.assertNotEqual(r_bad_msg.returncode, 0)
            self.assertIn("relay-repo-guard", r_bad_msg.stderr)

            # 3) コミットメッセージもクリーンなら通過
            r_ok = _run_git(repo, "commit", "-m", "Q121 汎用サンプルのメモを追加", env=hook_env)
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)


if __name__ == "__main__":
    unittest.main()
