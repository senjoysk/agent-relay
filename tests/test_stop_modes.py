#!/usr/bin/env python3
"""2つの止まり方（stop＝終わったら停止・stop --now＝すぐ停止）のテスト。

python3 tests/test_stop_modes.py で流す（クラスごとに分けて並行に流してよい）。偽の claude・codex と短い秒数だけを使う。
"""
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）
import test_idle_watch as iw  # noqa: E402

sys.path.insert(0, str(iw.ROOT / "dashboard"))
import stop_view  # noqa: E402

wait_for = iw.wait_for
# 会話の役：commit(名前) で1件コミットし、wait_go(名前) は印のファイル <名前>.go が置かれるまで待つ
HELP = """
def commit(name, text='x'):
    pathlib.Path(name).write_text(text)
    for a in (['add', name], ['-c','user.name=t','-c','user.email=t@example.invalid','commit','-qm','add ' + name]):
        subprocess.run(['git'] + a, check=True)
def wait_go(name):
    (D / (name + '.started')).touch()
    while not (D / (name + '.go')).exists(): time.sleep(0.05)
"""
ORPHAN = ("subprocess.Popen(['/bin/sh','-c','/bin/sh -c \"$0\" sh \"$1\" & sleep 0.3',%r,str(D/'orphan.pid')],"
          "stdout=subprocess.DEVNULL,start_new_session=True).wait()\n" % iw.LOOP)


class StopBase(iw.RelayBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.release_all)

    def release_all(self):
        for x in ("Q01", "Q02", "Q03", "verify", "fix"):
            (self.dir / f"{x}.go").touch()

    def make(self, body, items=("Q01",), lanes=1, config="", **env):
        self.project(HELP + body, items=items)
        with (self.proj / "config").open("a") as f:
            f.write(f"LANES={lanes}\n{config}")
        self.env.update(IDLE_KILL="60", MERGE_RETRY_SEC="2", **env)

    def read_fix_prompt(self):
        """直しの起こし直しの指示には項目の行などがないので、スタブが読む指示に足しておく（レーン1・Q01 だけのテスト用）。"""
        c = self.dir / "claude"
        text = c.read_text()
        self.assertIn("\nlane = ", text)
        c.write_text(text.replace("\nlane = ", f"\nif '--resume' in args: prompt += '\\nレーンのフォルダ：{self.proj}/lanes/1（\\n- 項目：Q01\\n'\nlane = ", 1)
                     .replace('re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1)', 're.findall(r"レーンのフォルダ：([^（\\n]+)", prompt)[-1]', 1))

    def cli(self, *args):
        return subprocess.run([str(iw.RELAY), "demo", *args], env=self.env, capture_output=True, text=True, timeout=90)

    def stop(self, *args):
        r = self.cli("stop", *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def started(self, name):
        try:
            wait_for((self.dir / f"{name}.started").exists, 40)
        except AssertionError:
            self.fail(f"{name} が始まらない\n" + self.out())

    def go(self, name):
        (self.dir / f"{name}.go").touch()

    def git(self, *a, repo=None):
        r = subprocess.run(["git", "-C", str(repo or self.dir / "repo"), *a], capture_output=True, text=True, env=self.env)
        return r.stdout

    def lane(self, name, n=1):
        f = self.proj / f"lanes/{n}/{name}"
        return f.read_text().strip() if f.exists() else ""

    def section(self, name):
        m = re.search(r"^## " + name + r"[^\n]*\n(.*?)(?=^## |\Z)", (self.proj / "queue.md").read_text(), re.S | re.M)
        return m.group(1) if m else ""

    def items(self):
        return [re.search(r"^- 項目：(?:-\s+)?(Q\d+|inbox)", x, re.M).group(1) for x in self.prompts() if "- 項目：" in x]

    def run_json(self):
        return json.loads((self.proj / "run.json").read_text())

    def ended(self, p, rc=4, timeout=60):
        try:
            got = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail("止まらない\n" + self.out())
        self.assertEqual(got, rc, self.out())
        self.assertFalse((self.proj / "stop").exists())

    def assertEmptyLane(self, n=1):
        self.assertEqual(self.lane("item", n), "", self.out())

    def assertNotCounted(self, n=1):
        self.assertFalse((self.proj / "backoff").exists())
        self.assertEqual(self.lane("item_fails", n), "")
        self.assertEqual(self.run_json()["consecutive_fails"], 0)

    def wait_phase(self, phase, n=1):
        wait_for(lambda: self.lane("phase", n) == phase, 40, f"phase={phase} にならない\n" + self.out())


class DrainTest(StopBase):
    """stop＝終わったら停止"""

    def test_working_item_is_merged_and_nothing_new_is_dispatched(self):
        self.make("wait_go(item); commit(item + '.txt'); finish(); result()\n", items=("Q01", "Q02"))
        p = self.start("9")
        self.started("Q01")
        out = self.stop()
        for x in ("終わったら停止（stop）を頼みました", "レーン1 Q01（作業（会話））", "main への取り込み", "レーンは空", "stop --now"):
            self.assertIn(x, out)
        st = self.cli("status").stdout
        self.assertIn("停止待ち：終わったら停止", st)
        self.assertIn("停止までに残っている項目：レーン1 Q01", st)
        rep = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual((rep["stop_kind"], rep["stopping_in_progress"], rep["left_items"][0]["item"]), ("drain", True, "Q01"))
        self.go("Q01")
        self.ended(p)
        self.assertEmptyLane()
        self.assertIn("add Q01.txt", self.git("log", "--format=%s", "main"))
        self.assertIn("Q01 済んだ", self.section("済んだもの"))
        self.assertIn("Q02", self.section("次にやる"))
        self.assertEqual(self.items(), ["Q01"])
        self.assertIn("終わったら停止で止まった。レーンは空", self.out())
        self.assertEqual(self.run_json()["stop_code"], "manual_stop")
        self.assertIn("終わったら停止（レーンは空）", self.run_json()["stop_reason"])

    def test_other_lane_merges_while_one_is_still_talking(self):
        self.make("wait_go(item); commit(item + '.txt'); finish(); result()\n", items=("Q01", "Q02", "Q03"), lanes=2)
        p = self.start("9")
        self.started("Q01"), self.started("Q02")
        self.stop()
        self.go("Q02")
        wait_for(lambda: "Q02 済んだ" in self.section("済んだもの"), 40, "ほかのレーンの会話を待たずに取り込むはず\n" + self.out())
        wait_for(lambda: self.lane("item", 2) == "")
        self.assertIsNone(p.poll())
        self.assertIn("Q01", self.lane("item", 1))
        self.go("Q01")
        self.ended(p)
        self.assertEmptyLane(1), self.assertEmptyLane(2)
        self.assertEqual(sorted(self.items()), ["Q01", "Q02"])
        self.assertIn("add Q01.txt", self.git("log", "--format=%s", "main"))

    def test_verify_failure_is_fixed_and_merged(self):
        """停止を頼んだあとの rebase・検証の失敗・直しの起こし直し・検証のやり直しまで進む。"""
        self.make("if '--resume' in args:\n"
                  "    commit('ok.txt'); lane.joinpath('state').write_text('CONTINUE\\n'); result(); sys.exit(0)\n"
                  "wait_go(item); commit('a.txt'); finish(); result()\n",
                  config="VERIFY_CMD='[ -e ok.txt ]'\nVERIFY_RETRY=transient\nVERIFY_ALWAYS=1\n")
        self.read_fix_prompt()
        p = self.start("9")
        self.started("Q01")
        self.stop()
        self.go("Q01")
        self.ended(p)
        self.assertEmptyLane()
        self.assertEqual(self.git("ls-tree", "--name-only", "main").split(), ["a.txt", "ok.txt"])
        self.assertIn("起こし直し（verify", self.out())

    def test_item_failure_is_retried_until_the_lane_is_empty(self):
        self.make("if nth == 1: wait_go(item)\nresult()\n", items=("Q01", "Q02"))
        p = self.start("9")
        self.started("Q01")
        self.stop()
        self.go("Q01")
        self.ended(p)
        self.assertEqual(self.items(), ["Q01", "Q01"])
        self.assertIn("停止の前に続きから起こし直す（1回目）", self.out())
        self.assertIn("Q01", self.section("止めたもの"))
        self.assertEmptyLane()

    def test_gives_up_when_repo_cannot_take_the_merge(self):
        self.make("commit('a.txt'); wait_go(item); finish(); result()\n")
        p = self.start("9")
        self.started("Q01")
        (self.dir / "repo/a.txt").write_text("人の直しかけ")
        self.stop()
        self.go("Q01")
        self.ended(p)
        self.assertEqual((self.lane("item"), self.lane("phase")), ("Q01", "merging"))
        self.assertIn("REPO の直しかけと重なる", self.lane("left_why"))
        self.assertIn("レーン1 Q01（取り込み（rebase・検証）：停止を頼まれたが main に取り込めない", self.run_json()["stop_reason"])
        self.assertIn("残した理由：停止を頼まれたが", self.cli("status").stdout)
        (self.dir / "repo/a.txt").replace(self.dir / "moved")
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(self.items(), ["Q01"])
        self.assertIn("add a.txt", self.git("log", "--format=%s", "main"))

    def test_main_moved_during_verification_is_retried_at_once(self):
        """検証の間に main が進んだら、待たずに載せ直す。検証の中の SIGINT は既定のまま（裏で起こしても無視にならない）。"""
        self.make("commit('a.txt'); finish(); result()\n", config="VERIFY_ALWAYS=1\nVERIFY_CMD='sh \"$TEST_DIR/verify.sh\"'\n")
        self.env["MERGE_RETRY_SEC"] = "600"
        (self.dir / "verify.sh").write_text(
            f"{sys.executable} -c 'import signal,sys; sys.exit(signal.getsignal(signal.SIGINT) is signal.SIG_IGN)' || exit 1\n"
            'echo x >> "$TEST_DIR/verified"\n[ -e "$TEST_DIR/moved" ] && exit 0\ntouch "$TEST_DIR/moved"\n'
            'git -C "$TEST_DIR/repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m moved\n')
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual((self.dir / "verified").read_text().count("x"), 2, self.out())
        self.assertEqual(self.git("log", "--format=%s", "-2", "main").splitlines(), ["add a.txt", "moved"])

    def test_waiting_for_the_repo_is_cut_short_by_stop(self):
        """取り込み待ちに入ったあとに頼まれても、もう1回試して諦める。"""
        self.make("commit('a.txt'); wait_go(item); finish(); result()\n")
        self.env["MERGE_RETRY_SEC"] = "600"
        p = self.start("9")
        self.started("Q01")
        (self.dir / "repo/a.txt").write_text("人の直しかけ")
        self.go("Q01")
        wait_for(lambda: self.lane("waiting_merge"), 40)
        self.stop()
        self.ended(p)
        self.assertEqual(self.lane("phase"), "merging")

    def test_does_not_wait_for_backoff(self):
        self.make("sys.exit(1)\n")
        p = self.start("9")
        wait_for(lambda: "待ってやり直す" in self.out(), 40)
        self.assertIn("終わったら停止", self.stop())
        self.ended(p)
        self.assertEqual(self.lane("item"), "Q01")
        self.assertIn("全体の待機中", self.lane("left_why"))

    def test_global_failure_during_drain_goes_to_the_next_start(self):
        self.make("wait_go(item); sys.exit(1)\n")
        p = self.start("9")
        self.started("Q01")
        self.stop()
        self.go("Q01")
        self.ended(p)
        self.assertIn("停止が頼まれているので待たずに止まる", self.out())
        self.assertEqual(self.items(), ["Q01"])

    def test_old_empty_mark_means_drain(self):
        self.make("wait_go(item); commit('a.txt'); finish(); result()\n", items=("Q01", "Q02"))
        p = self.start("9")
        self.started("Q01")
        (self.proj / "stop").touch()
        self.assertEqual(json.loads(self.cli("status", "--json").stdout)["stop_kind"], "drain")
        self.go("Q01")
        self.ended(p)
        self.assertEmptyLane()
        self.assertEqual(self.items(), ["Q01"])


class NowTest(StopBase):
    """stop --now＝すぐ停止"""

    def test_conversation_and_orphans_are_stopped_and_work_continues_at_next_start(self):
        self.make("if nth == 1:\n"
                  "    commit('a.txt'); open('draft.txt','w').write('書きかけ')\n"
                  "    loop('w'); " + ORPHAN +
                  "    time.sleep(1.5); wait_go(item)\n"
                  "assert open('draft.txt').read() == '書きかけ'\ncommit('draft.txt', 'done'); finish(); result()\n", items=("Q01", "Q02"))
        self.env["POLL_INTERVAL"] = "60"   # 見回りの待ちを待たずに気づく
        p = self.start("1")
        w, orphan = self.pid("w"), self.pid("orphan")
        self.started("Q01")
        began = time.monotonic()
        out = self.stop("--now")
        for x in ("すぐ停止（stop --now）を頼みました", "レーン1 Q01（作業（会話））", "変更・コミット・段階ごとレーンに残る", "もう一方：agent-relay demo stop"):
            self.assertIn(x, out)
        self.ended(p, timeout=45)
        self.assertLess(time.monotonic() - began, 45)
        self.assertGone(w), self.assertGone(orphan)
        self.assertEqual((self.lane("item"), self.lane("phase")), ("Q01", "work"))
        wt = self.dir / "lanes/1"
        self.assertEqual((wt / "draft.txt").read_text(), "書きかけ")
        self.assertIn("add a.txt", self.git("log", "--format=%s", "main..HEAD", repo=wt))
        self.assertNotCounted()
        self.assertIn("すぐ停止で止まった。残り：レーン1 Q01（作業（会話）：人がすぐ停止で止めた）", self.out())
        self.assertIn("すぐ停止", self.run_json()["stop_reason"])
        self.env["POLL_INTERVAL"] = "1"
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(self.items(), ["Q01", "Q01"])
        self.assertIn("人がすぐ停止で止めた（会話の失敗ではない）", self.prompts()[1])
        self.assertIn("Q01 済んだ", self.section("済んだもの"))
        self.assertEqual(self.git("show", "main:draft.txt"), "done")

    def test_verification_is_stopped_with_its_orphans(self):
        """検証の途中で止めると、子孫・孤児が残らず、main は変わらず、次の start は会話を起こさずに検証からやり直す。"""
        self.make("commit('a.txt'); finish(); result()\n", config="VERIFY_ALWAYS=1\nVERIFY_CMD='sh \"$TEST_DIR/verify.sh\"'\n")
        (self.dir / "verify.sh").write_text(
            '[ -e "$TEST_DIR/verify.go" ] && exit 0\n'
            f"/bin/sh -c '/bin/sh -c \"$0\" sh \"$1\" & sleep 0.3' '{iw.LOOP}' \"$TEST_DIR/vorphan.pid\" >/dev/null\n"
            f'{sys.executable} -c "{iw.DEAF}" "$TEST_DIR/deaf.pid"\n')
        p = self.start("1")
        pids = [self.pid("vorphan"), self.pid("deaf")]
        before = self.git("rev-parse", "main")
        time.sleep(1)
        self.assertIn("取り込み（rebase・検証）", self.stop("--now"))
        self.ended(p)
        for x in pids:
            self.assertGone(x)
        self.assertEqual(self.lane("phase"), "merging")
        self.assertEqual(self.git("rev-parse", "main"), before)
        self.assertNotCounted()
        self.go("verify")
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(self.items(), ["Q01"])
        self.assertIn("add a.txt", self.git("log", "--format=%s", "main"))

    def test_codex_review_is_stopped_and_resumed(self):
        self.make("commit('a.txt'); finish(); result()\n", config='REVIEW_BACKEND=codex\nCODE_PATHS="a.txt"\n')
        codex = self.dir / "codex"
        codex.write_text("#!/bin/sh\necho $$ > \"$TEST_DIR/codex.pid\"\nexec sleep 60\n")
        codex.chmod(0o755)
        self.env["CODEX_BIN"] = str(codex)
        p = self.start("1")
        x = self.pid("codex")
        self.stop("--now")
        self.ended(p)
        self.assertGone(x)
        self.assertEqual((self.lane("phase"), self.lane("item")), ("reviewing", "Q01"))
        self.assertNotCounted()
        (self.dir / "codex.pid").replace(self.dir / "codex.old")
        p = self.start("1")
        self.pid("codex")   # 会話ではなくレビューからやり直す
        self.assertEqual(self.items(), ["Q01"])
        self.stop("--now")
        self.ended(p)

    def test_merge_in_progress_is_finished_first(self):
        """main への取り込み（ここでは git の post-merge hook で長くする）の途中なら、取り込みと後始末を終えてから止まる。"""
        self.make("commit('a.txt'); finish(); result()\n", items=("Q01", "Q02"))
        hook = self.dir / "repo/.git/hooks/post-merge"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text('#!/bin/sh\ntouch "$TEST_DIR/merge.started"\nsleep 3\ntouch "$TEST_DIR/merge.done"\n')
        hook.chmod(0o755)
        p = self.start("9")
        self.started("merge")
        self.stop("--now")
        self.ended(p)
        self.assertTrue((self.dir / "merge.done").exists())
        self.assertEmptyLane()
        self.assertIn("Q01 済んだ", self.section("済んだもの"))
        self.assertIn("add a.txt", self.git("log", "--format=%s", "main"))
        self.assertEqual(self.items(), ["Q01"])

    def test_lane_waiting_for_the_merge_lock_also_stops(self):
        self.make("commit(item + '.txt'); finish(); result()\n", items=("Q01", "Q02"), lanes=2,
                  config="VERIFY_ALWAYS=1\nVERIFY_CMD='touch \"$TEST_DIR/verify.started\"; exec sleep 120'\n")
        p = self.start("9")
        self.started("verify")
        self.wait_phase("merging", 1), self.wait_phase("merging", 2)
        self.stop("--now")
        self.ended(p, timeout=40)
        self.assertEqual([self.lane("phase", n) for n in (1, 2)], ["merging", "merging"])
        self.assertNotCounted()

    def test_stopped_while_fixing_a_failed_merge(self):
        """取り込みの直しの途中で止めると、書きかけが残り、次の会話に取り込めなかった理由と出力を伝える。"""
        self.make("if '--resume' in args:\n"
                  "    open('draft.txt','w').write('書きかけ'); wait_go('fix')\n"
                  "if nth == 3:\n"
                  "    assert open('draft.txt').read() == '書きかけ'; commit('draft.txt'); commit('ok.txt')\n"
                  "else: commit('a.txt')\n"
                  "finish(); result()\n",
                  config="VERIFY_CMD='echo ok.txt-is-missing; [ -e ok.txt ]'\nVERIFY_RETRY=transient\nVERIFY_ALWAYS=1\n")
        self.read_fix_prompt()
        p = self.start("1")
        self.started("fix")
        self.assertIn("直し", self.stop("--now"))
        self.ended(p)
        self.assertEqual((self.lane("phase"), self.lane("item")), ("fixing", "Q01"))
        self.assertNotCounted()
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), 3)
        self.assertIn("main に取り込めなかった", self.prompts()[2])
        self.assertIn("ok.txt-is-missing", self.prompts()[2])
        self.assertIn("ok.txt", self.git("ls-tree", "--name-only", "main").split())

    def codex(self, script):
        import test_codex_review
        c = self.dir / "codex"
        c.write_text(test_codex_review.STUB_CODEX)
        c.chmod(0o755)
        self.env.update(CODEX_BIN=str(c), TEST_TRACE_DIR=str(self.dir), TEST_CODEX_SCRIPT=script)

    def codex_calls(self):
        return len((self.dir / "codex_calls.jsonl").read_text().splitlines())

    def test_stopped_while_fixing_a_review_finding(self):
        """レビューの指摘の直しの途中で止めると、書きかけを残したまま同じ指摘の直しから続ける。"""
        self.make("if '--resume' in args:\n"
                  "    if nth == 2: open('draft.txt','w').write('書きかけ'); wait_go('fix')\n"
                  "    assert open('draft.txt').read() == '書きかけ'; commit('draft.txt')\n"
                  "else: commit('a.txt')\n"
                  "finish(); result()\n", config='REVIEW_BACKEND=codex\nCODE_PATHS="a.txt draft.txt"\n')
        self.codex("fix,pass")
        self.read_fix_prompt()
        p = self.start("1")
        self.started("fix")
        self.stop("--now")
        self.ended(p)
        self.assertEqual((self.lane("phase"), self.lane("item")), ("review_fixing", "Q01"))
        self.assertNotCounted()
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual((len(self.prompts()), self.codex_calls()), (3, 2))
        self.assertIn("bug found", self.prompts()[2])
        self.assertIn("draft.txt", self.git("ls-tree", "--name-only", "main").split())

    def test_stopped_while_fixing_a_finding_after_the_merge_fix(self):
        """レビューに通ったあと、取り込みの直しの再レビューの指摘を直す途中で止めると、レビューからやり直す。"""
        self.make("if nth == 3: wait_go('fix')\n"
                  "commit('ok.txt' if '--resume' in args else 'a.txt'); finish(); result()\n",
                  config='REVIEW_BACKEND=codex\nCODE_PATHS="a.txt ok.txt"\n'
                         "VERIFY_CMD='[ -e ok.txt ]'\nVERIFY_RETRY=transient\nVERIFY_ALWAYS=1\n")
        self.codex("pass,fix,pass")
        self.read_fix_prompt()
        p = self.start("1")
        self.started("fix")
        self.stop("--now")
        self.ended(p)
        self.assertEqual(self.lane("item"), "Q01")
        self.assertNotCounted()
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual((len(self.prompts()), self.codex_calls()), (3, 3))
        self.assertIn("ok.txt", self.git("ls-tree", "--name-only", "main").split())

    def test_drain_then_now(self):
        self.make("wait_go(item); finish(); result()\n")
        p = self.start("9")
        self.started("Q01")
        self.stop()
        out = self.stop("--now")
        self.assertRegex(out, r"終わったら停止（.* に依頼）を、すぐ停止に切り替えました")
        self.ended(p)
        self.assertEqual((self.lane("item"), self.lane("phase")), ("Q01", "work"))
        # 残りがあるまま、停止の印つきで起動しても、会話を始めずに止まり、残りはそのまま
        (self.proj / "stop").touch()
        self.ended(self.start("9"))
        self.assertEqual((self.lane("item"), self.items()), ("Q01", ["Q01"]))

    def test_failure_count_is_kept_as_it_was(self):
        self.make("if nth == 1: result(); sys.exit(0)\nwait_go(item)\n")
        p = self.start("9")
        self.started("Q01")
        self.assertEqual(self.lane("item_fails"), "1")
        self.stop("--now")
        self.ended(p)
        self.assertEqual(self.lane("item_fails"), "1")
        self.assertFalse((self.proj / "backoff").exists())


class RequestTest(StopBase):
    """依頼の重なり・停止待ちの start・引数・表示"""

    def test_repeated_requests_and_start_while_stopping(self):
        self.make("wait_go(item); finish(); result()\n")
        p = self.start("9")
        self.started("Q01")
        self.stop()
        mark = (self.proj / "stop").read_text()
        again = self.stop()
        self.assertIn("もう頼まれています（二重の依頼）", again)
        self.assertRegex(again, r"いまの停止：終わったら停止（\d{4}-\d\d-\d\d \d\d:\d\d:\d\d に依頼）")
        self.assertEqual((self.proj / "stop").read_text(), mark)
        run_id = self.run_json()["run_id"]
        env = dict(self.env, AGENT_RELAY_LAUNCH_BACKEND="detached")
        r = subprocess.run([str(iw.RELAY), "demo", "start"], env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("停止を待っているところなので、何も起動しませんでした", r.stderr)
        self.assertIn("終わったら停止", r.stderr)
        self.assertEqual(self.run_json()["run_id"], run_id)
        self.assertTrue((self.proj / "stop").exists())
        self.go("Q01")
        self.ended(p)

    def test_unknown_arguments_do_nothing(self):
        self.make("wait_go(item); finish(); result()\n")
        p = self.start("1")
        self.started("Q01")
        for args in (["--nwo"], ["now"], ["--now", "--now"], ["--now", "x"], [""]):
            with self.subTest(args=args):
                r = self.cli("stop", *args)
                self.assertEqual(r.returncode, 2)
                self.assertIn("何もしていない", r.stderr)
                self.assertFalse((self.proj / "stop").exists())
        self.assertIsNone(p.poll())
        self.go("Q01")
        self.assertEqual(p.wait(timeout=40), 0, self.out())

    def test_stop_without_a_loop_leaves_no_mark(self):
        self.make("finish(); result()\n")
        for args in ([], ["--now"]):
            self.assertIn("ループは動いていません", self.stop(*args))
            self.assertFalse((self.proj / "stop").exists())

    def test_old_loop_is_warned_and_not_signaled(self):
        """種類を知らない版（run.json に stop_kinds がない）には合図を送らず、そう知らせる。"""
        self.make("wait_go(item); finish(); result()\n")
        p = self.start("9")
        self.started("Q01")
        wait_for(lambda: self.run_json().get("stop_kinds"))
        meta = self.run_json()
        del meta["stop_kinds"]
        (self.proj / "run.json").write_text(json.dumps(meta))
        self.assertIn("停止の種類を知らない前の版", self.stop())
        self.go("Q01")
        self.ended(p)

    def test_dashboard_shows_kind_and_what_is_left(self):
        self.make("wait_go(item); finish(); result()\n")
        (self.proj / "dashboard.json").write_text(json.dumps({"title": "demo", "goal": "t", "scope": []}))
        p = self.start("9")
        self.started("Q01")
        self.stop()

        def now():
            txt = (self.proj / "dashboard-now.js").read_text()
            return json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
        d = now()
        self.assertRegex(d["stop_text"], "停止待ち：終わったら停止（.* に依頼）")
        self.assertEqual((d["stop_kind"], d["stop_left"]), ("drain", "レーン1 Q01（作業（会話））"))
        import serve
        old = os.environ.get("AGENT_RELAY_HOME")
        os.environ["AGENT_RELAY_HOME"] = str(self.dir / "home")
        try:
            html = serve.render_index_html(str(self.dir / "home"))
        finally:
            os.environ.pop("AGENT_RELAY_HOME") if old is None else os.environ.update(AGENT_RELAY_HOME=old)
        self.assertIn("停止待ち：終わったら停止", html)
        self.assertIn("停止までに残っている項目：レーン1 Q01", html)
        self.stop("--now")
        self.ended(p)
        wait_for(lambda: now()["status"] == "STOPPED")
        self.assertIn("すぐ停止", now()["stop_reason"])
        wait_for(lambda: "残した理由：人がすぐ停止で止めた" in now()["lanes"][0]["tag"])


class MarkTest(iw.Base):
    def test_now_is_never_turned_back(self):
        d = str(self.dir)
        self.assertIsNone(stop_view.read_mark(d))
        mark, before = stop_view.write_mark(d, "drain", 100)
        self.assertEqual((mark["kind"], mark["epoch"], before), ("drain", 100, None))
        mark, before = stop_view.write_mark(d, "now", 200)
        self.assertEqual((mark["kind"], mark["epoch"], before["kind"]), ("now", 200, "drain"))
        mark, before = stop_view.write_mark(d, "drain", 300)
        self.assertEqual((mark["kind"], mark["epoch"], before["kind"]), ("now", 200, "now"))

    def test_hand_written_marks(self):
        f = self.dir / "stop"
        for text, kind in (("", "drain"), ("now", "now"), (" now \n", "now"), ("なにか\n", "drain"), ("now\n12x\n", "now"), ("NOW", "drain")):
            f.write_text(text)
            os.utime(f, (1000, 1000))
            m = stop_view.read_mark(str(self.dir))
            self.assertEqual((m["kind"], m["epoch"]), (kind, 1000), text)
            # 取りまとめ（zsh）の読み方とそろっている
            src = (iw.ROOT / "bin/agent-relay").read_text()
            fn = src[src.index("stop_now_requested() {"):]
            fn = fn[:fn.index("\n}\n") + 3]
            r = subprocess.run(["zsh", "-f", "-c", f"STOPFLAG={f}\n{fn}stop_now_requested"])
            self.assertEqual(r.returncode == 0, kind == "now", text)


class ServiceTest(StopBase):
    """start（裏の監視つき）での停止・取りまとめが落ちたとき・監視への SIGTERM"""

    def out(self):
        f = self.proj / "service/coordinator.log"
        return f.read_text(errors="replace") if f.exists() else ""

    def begin(self):
        c = self.dir / "claude"   # 裏の起動は決まった環境変数しか渡さないので、置き場を書き込んでおく
        c.write_text(c.read_text().replace('os.environ["TEST_DIR"]', repr(str(self.dir))))
        self.env.update(AGENT_RELAY_LAUNCH_BACKEND="detached", AGENT_RELAY_DISABLE_CAFFEINATE="1", AGENT_RELAY_LOGIN_SESSION="t",
                        AGENT_RELAY_RECOVERY_DELAYS="300,300,300", RELAY_SERVICE_TICK="0.1", AGENT_RELAY_START_TIMEOUT="80")
        r = self.cli("start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.addCleanup(self.end_service)

    def end_service(self):
        """このテストが起こした監視が残っていれば止める（番号は run.json のもの）。"""
        pid = self.run_json().get("service_pid")
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            wait_for(lambda: not iw.alive(pid), 60)

    def settled(self):
        wait_for(lambda: self.run_json()["status"] == "STOPPED" and not self.run_json().get("service_pid"), 60, str(self.run_json()))
        self.assertFalse((self.proj / "stop").exists())
        return self.run_json()

    def test_stop_now_and_continue(self):
        self.make("if nth == 1: wait_go(item)\ncommit('a.txt'); finish(); result()\n")
        self.begin()
        self.started("Q01")
        self.stop("--now")
        m = self.settled()
        self.assertEqual((m["stop_code"], m["stop_kind"], m["recovery_attempts"]), ("manual_stop", "now", 0))
        self.assertEqual(self.lane("phase"), "work")
        self.assertEqual(self.cli("start").returncode, 0)
        wait_for(lambda: self.run_json()["status"] == "DONE", 60)
        self.assertEqual(self.items(), ["Q01", "Q01"])

    def test_sigterm_to_the_service_is_stop_now(self):
        self.make("loop('w'); wait_go(item)\n")
        self.begin()
        self.started("Q01")
        w = self.pid("w")
        os.kill(self.run_json()["service_pid"], signal.SIGTERM)
        m = self.settled()
        self.assertEqual((m["stop_code"], m["stop_kind"]), ("manual_stop", "now"))
        self.assertGone(w)
        self.assertNotCounted()

    def lose_coordinator(self):
        self.make("loop('w'); wait_go(item); commit('a.txt'); finish(); result(); os.killpg(int((D/'w.pid').read_text()), 9)\n")
        self.begin()
        self.started("Q01")
        w = self.pid("w")
        os.kill(self.run_json()["coordinator_pid"], signal.SIGKILL)
        wait_for(lambda: self.run_json()["status"] == "RECOVERING", 40)
        return w

    def test_lane_left_by_a_dead_coordinator_is_awaited(self):
        """取りまとめが落ちたあとの stop は、残ったレーンの取り込みを待ち、復旧しない。"""
        self.lose_coordinator()
        self.stop()
        time.sleep(1)
        self.assertEqual(self.run_json()["status"], "RECOVERING")
        self.go("Q01")
        m = self.settled()
        self.assertIn("add a.txt", self.git("log", "--format=%s", "main"))
        self.assertEqual((m["stop_code"], m["stop_kind"]), ("manual_stop", "drain"))
        self.assertIn("レーン1 Q01（取り込み済み・後始末の前）", m["stop_reason"])

    def test_lane_left_by_a_dead_coordinator_is_stopped(self):
        """待っている間の stop --now は、残ったレーンも子孫ごと止める。"""
        w = self.lose_coordinator()
        self.stop()
        self.stop("--now")
        m = self.settled()
        self.assertGone(w)
        self.assertEqual((m["stop_code"], m["stop_kind"], self.lane("phase")), ("manual_stop", "now", "work"))
        self.assertIn("レーン1 Q01（作業（会話）：人がすぐ停止で止めた）", m["stop_reason"])


if __name__ == "__main__":
    unittest.main()
