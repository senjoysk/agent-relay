#!/usr/bin/env python3
"""queue-edit insert（--top / --after / Q? 採番 / バリデーション / 並行採番）のテスト。

python3 tests/test_queue_edit_insert.py で流す。
"""
import concurrent.futures
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

# レーン内（agent-relay 配下）で流すと親の AGENT_RELAY_*・RELAY_NAME/LANE/TMP/REVIEW_EXTERNAL が子の agent-relay に漏れる（Q32・Q44）。
# テストは必要な値を自分で与えるので、読み込み時に取り除く。
for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
RELAY_OPS = ROOT / "bin" / "relay-ops"


def run_git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def init_repo(path):
    path.mkdir(parents=True)
    run_git(path, "init", "-b", "main")
    run_git(path, "config", "user.name", "Test User")
    run_git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("init\n", encoding="utf-8")
    run_git(path, "add", "README.md")
    run_git(path, "commit", "-m", "init")


def parse_sections(text):
    sections = {}
    cur = None
    for line in text.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            sections.setdefault(cur, [])
        elif cur is not None and line.startswith("- "):
            sections[cur].append(line)
    return sections


class QueueEditInsertTest(unittest.TestCase):
    def _setup(self, base, queue_text, exclusive_groups=None):
        home = base / "relay-home"
        repo = base / "repo"
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        cfg = f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\n'
        if exclusive_groups is not None:
            cfg += f'EXCLUSIVE_GROUPS="{" ".join(exclusive_groups)}"\n'
        (proj / "config").write_text(cfg, encoding="utf-8")
        (proj / "queue.md").write_text(queue_text, encoding="utf-8")
        env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(home),
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        return proj, env

    def test_insert_top_adds_right_below_todo_heading(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                "次の番号：Q10\n\n## 次にやる\n- Q01 最初\n- Q02 二番目\n\n## 済んだもの\n- Q00 済み\n",
            )
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q10 [仕切り] 先頭に足す"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            secs = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"],
                ["- Q10 [仕切り] 先頭に足す", "- Q01 最初", "- Q02 二番目"],
            )
            self.assertEqual(secs["済んだもの"], ["- Q00 済み"])
            self.assertFalse((proj / "queue.md.edit").exists())

    def test_insert_after_adds_below_target_in_todo(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                "次の番号：Q10\n\n## 次にやる\n- Q01 最初\n- Q02 二番目\n\n## 済んだもの\n- Q00 済み\n",
            )
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--after", "Q01", "- Q10 [Opus] Q01の次"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            secs = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"],
                ["- Q01 最初", "- Q10 [Opus] Q01の次", "- Q02 二番目"],
            )
            self.assertEqual(secs["済んだもの"], ["- Q00 済み"])

    def test_insert_after_done_item_fails_and_writes_nothing(self):
        """Q827 がすでに「済んだもの」に移っている場合、--after Q827 は失敗して何も書かない。"""
        with tempfile.TemporaryDirectory() as td:
            original = (
                "次の番号：Q839\n\n"
                "## 次にやる\n"
                "- Q699 次の項目\n\n"
                "## 済んだもの\n"
                "- Q827 もう済んだ項目（712b7cdc）\n"
            )
            proj, env = self._setup(pathlib.Path(td), original)
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--after", "Q827", "- Q838 [仕切り] 新しい項目"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertEqual((proj / "queue.md").read_text(encoding="utf-8"), original)
            self.assertFalse((proj / "queue.md.edit").exists())
            self.assertFalse((proj / "queue.md.base").exists())
            self.assertFalse((proj / "queue.md.base.sha").exists())

    def test_insert_after_does_not_match_prefix_id(self):
        with tempfile.TemporaryDirectory() as td:
            original = (
                "次の番号：Q90\n\n"
                "## 次にやる\n"
                "- Q827 長い番号\n\n"
                "## 済んだもの\n"
            )
            proj, env = self._setup(pathlib.Path(td), original)
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--after", "Q82", "- Q90 新しい"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertEqual((proj / "queue.md").read_text(encoding="utf-8"), original)

    def test_insert_rejects_invalid_lines_and_broken_tags(self):
        bad_lines = [
            "Q10 ハイフンなし",
            "- 10 Qなし",
            "- Q10abc 番号の区切りなし",
            "- Q10 [仕切り 閉じ忘れ",
            "- Q10 仕切り] 開き忘れ",
            "- Q10 ［仕切り］ 全角括弧",
            "- Q10 [仕切] 略記",
            "- Q10 [ 仕切り ] 余分な空白",
            "- Q10 [opus] 小文字タグ",
            "- Q10 [未知タグ] 定義外の先頭タグ",
            "- Q10 複数行\n- Q11 二行目",
        ]
        with tempfile.TemporaryDirectory() as td:
            original = "次の番号：Q10\n\n## 次にやる\n- Q01 最初\n\n## 済んだもの\n"
            proj, env = self._setup(pathlib.Path(td), original)
            for bad in bad_lines:
                with self.subTest(bad=bad):
                    res = subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "insert", "--top", bad],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(res.returncode, 0, f"should reject: {bad!r}")
                    self.assertEqual((proj / "queue.md").read_text(encoding="utf-8"), original)
                    self.assertFalse((proj / "queue.md.edit").exists())

    def test_insert_fails_when_already_editing(self):
        with tempfile.TemporaryDirectory() as td:
            original = "次の番号：Q10\n\n## 次にやる\n- Q01 最初\n\n## 済んだもの\n"
            proj, env = self._setup(pathlib.Path(td), original)
            subprocess.run([str(RELAY), "proj", "queue-edit", "begin"], env=env, check=True, capture_output=True)
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q10 新しい"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertTrue((proj / "queue.md.edit").exists())
            self.assertEqual((proj / "queue.md").read_text(encoding="utf-8"), original)

    def test_insert_q_placeholder_allocates_number_and_is_safe_with_concurrent_allocate(self):
        with tempfile.TemporaryDirectory() as td:
            original = "次の番号：Q100\n\n## 次にやる\n- Q01 最初\n\n## 済んだもの\n"
            proj, env = self._setup(pathlib.Path(td), original)

            def do_insert(idx):
                r = subprocess.run(
                    [str(RELAY), "proj", "queue-edit", "insert", "--top", f"- Q? [仕切り] 並行追加 {idx}"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                return ("insert", r.returncode, r.stdout, r.stderr)

            def do_allocate():
                r = subprocess.run(
                    [str(RELAY), "proj", "lock", "--", "python3", str(RELAY_OPS), "allocate-nums", str(proj), "3"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                return ("alloc", r.returncode, r.stdout.strip(), r.stderr)

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(do_insert, i) for i in range(4)] + [ex.submit(do_allocate) for _ in range(3)]
                results = [f.result() for f in futs]

            alloc_nums = []
            for kind, rc, out, err in results:
                self.assertEqual(rc, 0, f"{kind} failed: {out} {err}")
                if kind == "alloc":
                    alloc_nums.extend(out.split())

            text = (proj / "queue.md").read_text(encoding="utf-8")
            secs = parse_sections(text)
            inserted_nums = [re.match(r"^- (Q\d+)\b", l).group(1) for l in secs["次にやる"] if "並行追加" in l]
            self.assertEqual(len(inserted_nums), 4)
            self.assertEqual(len(alloc_nums), 9)
            all_nums = inserted_nums + alloc_nums
            self.assertEqual(len(all_nums), len(set(all_nums)), f"duplicate Q numbers: {all_nums}")
            self.assertEqual(set(all_nums), {f"Q{n}" for n in range(100, 113)})
            self.assertIn("次の番号：Q113", text)

    def test_insert_with_exclusive_and_barrier_options(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                "次の番号：Q10\n\n## 次にやる\n- Q01 既存1\n- Q02 既存2\n\n## 済んだもの\n- Q00 済み\n",
                exclusive_groups=["マイグレーション", "画面の枠"],
            )
            res = subprocess.run(
                [
                    str(RELAY), "proj", "queue-edit", "insert",
                    "--top",
                    "--exclusive", "マイグレーション",
                    "--exclusive", "Q01",
                    "- Q? [Opus] マイグレ追加",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            secs = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"][0],
                "- Q10 [Opus] [排他:マイグレーション] [排他:Q01] マイグレ追加",
            )

            res2 = subprocess.run(
                [
                    str(RELAY), "proj", "queue-edit", "insert",
                    "--after", "Q01",
                    "--barrier",
                    "- Q? 仕切り項目",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            secs2 = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(secs2["次にやる"][2], "- Q11 [排他:All] 仕切り項目")

            # 行に直接 [排他:...] を書く形も --exclusive と同じく通り、済んだものの Q 番号も許可
            res3 = subprocess.run(
                [
                    str(RELAY), "proj", "queue-edit", "insert",
                    "--top",
                    "- Q? [排他:画面の枠] [排他:Q00] 直接書いた排他",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res3.returncode, 0, res3.stderr)
            secs3 = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(secs3["次にやる"][0], "- Q12 [排他:画面の枠] [排他:Q00] 直接書いた排他")

    def test_insert_rejects_unknown_exclusive_group_or_unknown_q_or_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            original = "次の番号：Q10\n\n## 次にやる\n- Q01 既存\n\n## 済んだもの\n"
            proj, env = self._setup(
                pathlib.Path(td),
                original,
                exclusive_groups=["マイグレーション"],
            )
            bad_cases = [
                ["--top", "--exclusive", "存在しないグループ", "- Q10 未知グループ"],
                ["--top", "--exclusive", "Q999", "- Q10 存在しないQ"],
                ["--top", "--exclusive", "", "- Q10 空グループ"],
                ["--top", "- Q10 [排他:存在しないグループ] 直接未知グループ"],
                ["--top", "- Q10 [排他:Q999] 直接存在しないQ"],
                ["--top", "- Q10 [排他:] 空"],
                ["--top", "- Q10 [排他：マイグレーション] 全角コロン"],
                ["--top", "- Q10 ［排他:マイグレーション］ 全角括弧"],
                ["--top", "- Q10 [排他: マイグレーション] 余分な空白"],
            ]
            for args in bad_cases:
                with self.subTest(args=args):
                    res = subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "insert", *args],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(res.returncode, 0, f"should reject: {args!r}")
                    self.assertEqual((proj / "queue.md").read_text(encoding="utf-8"), original)
                    self.assertFalse((proj / "queue.md.edit").exists())
                    self.assertFalse((proj / "queue.md.base").exists())

    def test_insert_explicit_q_bumps_next_number_and_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                "次の番号：Q10\n\n## 次にやる\n- Q01 既存\n\n## 止めたもの（人が見る）\n- Q02 止めた\n\n## 済んだもの\n- Q00 済み\n",
            )
            # 稼働中レーンに予約済みの newnums がある状態も用意
            lane1 = proj / "lanes" / "1"
            lane1.mkdir(parents=True)
            (lane1 / "item").write_text("Q01\n", encoding="utf-8")
            (lane1 / "newnums").write_text("Q15 Q16 #100\n", encoding="utf-8")

            # 既存番号（todo / stopped / done / 予約済み newnums）は明示挿入を拒否
            for dup in ("Q01", "Q02", "Q00", "Q15"):
                with self.subTest(dup=dup):
                    before = (proj / "queue.md").read_text(encoding="utf-8")
                    res = subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "insert", "--top", f"- {dup} 重複テスト"],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(res.returncode, 0, f"should reject duplicate {dup}")
                    self.assertEqual((proj / "queue.md").read_text(encoding="utf-8"), before)

            # 明示 Q10 を挿入すると「次の番号」が Q11 に進み、直後の Q? は Q11 になる
            res1 = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q10 明示挿入"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res1.returncode, 0, res1.stderr)
            self.assertIn("次の番号：Q11", (proj / "queue.md").read_text(encoding="utf-8"))

            res2 = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q? 次の自動採番"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            text = (proj / "queue.md").read_text(encoding="utf-8")
            secs = parse_sections(text)
            self.assertEqual(secs["次にやる"][0], "- Q11 次の自動採番")
            self.assertIn("次の番号：Q12", text)

    def test_insert_q_placeholder_skips_used_and_reserved_numbers_when_next_is_stale(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                "次の番号：Q01\n\n## 次にやる\n- Q01 既存1\n- Q02 既存2\n\n## 済んだもの\n- Q03 済み\n",
            )
            lane1 = proj / "lanes" / "1"
            lane1.mkdir(parents=True)
            (lane1 / "item").write_text("Q01\n", encoding="utf-8")
            (lane1 / "newnums").write_text("Q04\n", encoding="utf-8")

            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q? 空き番号へ"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            text = (proj / "queue.md").read_text(encoding="utf-8")
            secs = parse_sections(text)
            self.assertEqual(secs["次にやる"][0], "- Q05 空き番号へ")
            self.assertIn("次の番号：Q06", text)

    def test_insert_barrier_and_exclusive_all_write_identical_line_without_config(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                "次の番号：Q10\n\n## 次にやる\n- Q01 既存\n\n## 済んだもの\n",
            )
            r1 = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "--barrier", "- Q? 同じ作業"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            r2 = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "--exclusive", "All", "- Q? 同じ作業"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            secs = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            # 番号以外の部分が完全に同じ [排他:All] の行になる
            self.assertEqual(secs["次にやる"][0], "- Q11 [排他:All] 同じ作業")
            self.assertEqual(secs["次にやる"][1], "- Q10 [排他:All] 同じ作業")
            self.assertNotIn("今は [排他:All] と書く", r1.stdout)
            self.assertNotIn("今は [排他:All] と書く", r2.stdout)

    def test_insert_direct_legacy_barrier_notifies_once_and_approval_gets_exclusive_all(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            proj, env = self._setup(
                base,
                "次の番号：Q900\n\n## 次にやる\n- Q01 既存\n\n## 済んだもの\n",
            )
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            osa_log = base / "osascript.log"
            fake_osa = fake_bin / "osascript"
            fake_osa.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                f"with open({str(osa_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(' '.join(sys.argv[1:]) + '\\n')\n",
                encoding="utf-8",
            )
            fake_osa.chmod(0o755)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            env["AGENT_RELAY_NOTIFIER_APP"] = ""

            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q? [仕切り] 古い書き方で挿入"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            expected_msg = "Q900 に [仕切り] がある。今は [排他:All] と書く"
            self.assertEqual(res.stdout.count(expected_msg), 1, res.stdout)
            self.assertTrue(osa_log.is_file())
            self.assertEqual(osa_log.read_text(encoding="utf-8").count(expected_msg), 1)
            secs = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(secs["次にやる"][0], "- Q900 [仕切り] 古い書き方で挿入")

            # [要承認] を挿入すると自動で [排他:All] が付く
            res2 = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q? [Opus] [要承認] 承認付き作業"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            secs2 = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(secs2["次にやる"][0], "- Q901 [Opus] [要承認] [排他:All] 承認付き作業")


if __name__ == "__main__":
    unittest.main()
