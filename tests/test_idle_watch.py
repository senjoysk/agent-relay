#!/usr/bin/env python3
"""区切りの会話の見張り（bin/relay-watch と、agent-relay の IDLE_KILL まわり）のテスト。

python3 tests/test_idle_watch.py で流す（クラスごとに分けて並行に流してよい）。偽の claude と短い秒数だけを使う。
止める・残すを確かめるプロセスは PID のファイルで見分け、テストが起こしたものだけを片付ける。
"""
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
WATCH = ROOT / "bin" / "relay-watch"

RESULT = json.dumps({"type": "result", "subtype": "success", "duration_ms": 50, "total_cost_usd": 0.01,
                     "usage": {"input_tokens": 10, "output_tokens": 5}, "num_turns": 1, "result": "ok"})

# 裏の作業の役。どれも最初に自分の PID を書く
BUSY = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid()))\nend=time.time()+float(sys.argv[2])\nwhile time.time()<end: pass"
TALK = ("import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid()))\nend=time.time()+float(sys.argv[2])\n"
        "while time.time()<end: print('.',flush=True); time.sleep(0.3)")
DEAF = ("import os,signal,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        "open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(60)")
LOOP = 'echo $$ > "$1"; until [ -f /nonexistent-relay ]; do echo waiting; sleep 0.5; done'


def alive(pid):
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(r) and not r.startswith("Z")


def wait_for(cond, timeout=30, msg="待っても条件がそろわない"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError(msg)


def pid_in(path):
    def read():
        try:
            return int(path.read_text())
        except (OSError, ValueError):
            return None
    return wait_for(read, msg=f"{path.name} に PID が書かれない")


class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="relay-idle-")
        self.addCleanup(td.cleanup)
        self.dir = pathlib.Path(td.name)
        self.addCleanup(self.kill_left)

    def kill_left(self):
        for f in self.dir.glob("*.pid"):
            try:
                os.kill(int(f.read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass

    def pid(self, name):
        return pid_in(self.dir / f"{name}.pid")

    def assertGone(self, pid):
        wait_for(lambda: not alive(pid), 5, f"PID {pid} が残っている")


class WatchTest(Base):
    """relay-watch だけを、偽の会話（result を書いて裏の作業を待つ python）に付けて確かめる。"""

    def talk(self, body, log_result=True):
        """偽の会話を起こす。body の中では bg(名前, argv, **kw) で裏の作業を起こせる。"""
        src = (
            "import os,subprocess,sys,time\n"
            f"D={str(self.dir)!r}; PY=sys.executable\n"
            f"BUSY={BUSY!r}; TALK={TALK!r}; DEAF={DEAF!r}; LOOP={LOOP!r}\n"
            "out=open(D+'/bg.out','a')\n"
            "def py(name,code,*a,**kw): return subprocess.Popen([PY,'-c',code,D+'/'+name+'.pid',*map(str,a)],stdout=out,stderr=out,**kw)\n"
            "def loop(name,**kw): return subprocess.Popen(['/bin/sh','-c',LOOP,'sh',D+'/'+name+'.pid'],stdout=out,stderr=out,**kw)\n"
            + (f"print({RESULT!r},flush=True)\n" if log_result else "print('{}',flush=True)\n")
            + body + "\n")
        self.log = self.dir / "talk.jsonl"
        self.token = f"t{os.getpid()}-{time.monotonic_ns()}"
        with self.log.open("w") as f:
            p = subprocess.Popen([sys.executable, "-c", src], stdout=f, stderr=subprocess.STDOUT,
                                 env=dict(os.environ, RELAY_WATCH_ID=self.token))
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def watch(self, p, idle=2, cap=60, grace=2):
        self.mark = self.dir / "mark"
        w = subprocess.Popen([str(WATCH), "--pid", str(p.pid), "--log", str(self.log), "--mark", str(self.mark),
                              "--token", self.token, "--idle", str(idle), "--max", str(cap), "--grace", str(grace)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (w.kill(), w.communicate()))
        return w

    def test_busy_background_is_not_cut(self):
        p = self.talk("b=py('b',BUSY,7); b.wait()")
        w = self.watch(p)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(w.wait(timeout=10), 0)
        self.assertFalse(self.mark.exists())

    def test_growing_output_is_not_cut(self):
        p = self.talk("b=py('b',TALK,7); b.wait()")
        self.watch(p)
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertFalse(self.mark.exists())

    def test_short_children_count_as_work(self):
        """1つずつは短い子を次々に起こす作業（子は見るたびに入れ替わる）も、動いていると数える。"""
        p = self.talk("b=subprocess.Popen(['/bin/sh','-c','i=0; while [ $i -lt 60 ]; do i=$((i+1)); "
                      "\"$0\" -c \"sum(range(4000000))\"; done',PY]); b.wait()")
        self.watch(p)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertFalse(self.mark.exists())

    def test_waiting_loops_are_cut(self):
        """待つだけのループは、文字を出していても・いくつ残っていても止める。"""
        p = self.talk("a=loop('a',start_new_session=True); b=loop('b'); a.wait()")
        w = self.watch(p)
        a, b = self.pid("a"), self.pid("b")
        self.assertEqual(p.wait(timeout=20), -signal.SIGTERM)
        self.assertEqual(w.wait(timeout=20), 0)
        self.assertGone(a), self.assertGone(b)
        self.assertRegex(self.mark.read_text(), r"^idle \d+$")

    def test_no_result_yet_is_not_cut(self):
        p = self.talk("time.sleep(5)", log_result=False)
        self.watch(p, idle=1)
        self.assertEqual(p.wait(timeout=20), 0)
        self.assertFalse(self.mark.exists())

    def test_cap_cuts_busy_work(self):
        p = self.talk("b=py('b',BUSY,60); b.wait()")
        w = self.watch(p, idle=1, cap=4)
        b = self.pid("b")
        self.assertEqual(p.wait(timeout=20), -signal.SIGTERM)
        self.assertEqual(w.wait(timeout=20), 0)
        self.assertGone(b)
        self.assertRegex(self.mark.read_text(), r"^max \d+$")

    def test_cap_smaller_than_idle_is_raised(self):
        """IDLE_KILL を上限より長くしている設定では、上限が先に効かない。"""
        p = self.talk("time.sleep(4)")
        self.watch(p, idle=30, cap=1)
        self.assertEqual(p.wait(timeout=20), 0)
        self.assertFalse(self.mark.exists())

    def test_descendants_and_orphans_are_all_stopped_and_others_stay(self):
        """孫・別のグループに移ったもの・親が先に消えたもの・TERM を無視するものまで止め、無関係のものは残す。"""
        other = subprocess.Popen([sys.executable, "-c", DEAF, str(self.dir / "other.pid")], start_new_session=True)
        same_group = subprocess.Popen(["/bin/sh", "-c", LOOP, "sh", str(self.dir / "same.pid")], stdout=subprocess.DEVNULL)
        self.addCleanup(lambda: [(x.kill(), x.wait()) for x in (other, same_group)])
        others = [self.pid("other"), self.pid("same")]
        body = (
            "time.sleep(1)\n"
            # 親の shell がすぐ終わる孤児（環境変数の印が見えない /bin/sh のループ）
            "subprocess.Popen(['/bin/sh','-c','/bin/sh -c \"$0\" sh \"$1\" & sleep 0.3',LOOP,D+'/orphan.pid'],stdout=out,start_new_session=True).wait()\n"
            # 親が先に消え、セッションも分けた python
            "subprocess.Popen([PY,'-c','import subprocess,sys; subprocess.Popen([sys.executable,\"-c\",sys.argv[1],sys.argv[2]],start_new_session=True)',DEAF,D+'/deaf.pid']).wait()\n"
            # 孫
            "g=subprocess.Popen([PY,'-c','import subprocess,sys; subprocess.Popen([\"/bin/sh\",\"-c\",sys.argv[1],\"sh\",sys.argv[2]],start_new_session=True).wait()',LOOP,D+'/grand.pid'],stdout=out)\n"
            "time.sleep(60)")
        p = self.talk(body)
        w = self.watch(p, idle=3)
        ours = [self.pid(n) for n in ("orphan", "deaf", "grand")]
        self.assertEqual(w.wait(timeout=30), 0)
        self.assertIsNotNone(p.poll() if p.poll() is not None else p.wait(timeout=5))
        for x in ours:
            self.assertGone(x)
        for x in others:
            self.assertTrue(alive(x), "無関係のプロセスまで止めた")

    def test_unwritable_mark_still_stops(self):
        p = self.talk("a=loop('a'); a.wait()")
        (self.dir / "mark").mkdir()
        w = self.watch(p)
        self.assertEqual(p.wait(timeout=20), -signal.SIGTERM)
        self.assertEqual(w.wait(timeout=20), 0)

    def test_term_stops_everything_and_leaves_no_mark(self):
        p = self.talk("a=loop('a',start_new_session=True); b=py('d',DEAF,start_new_session=True); b.wait()")
        w = self.watch(p, idle=60)
        a, d = self.pid("a"), self.pid("d")
        time.sleep(1)
        w.terminate()
        self.assertEqual(w.wait(timeout=15), 0)
        p.wait(timeout=5)
        self.assertGone(a), self.assertGone(d)
        self.assertFalse(self.mark.exists())

    def test_stop_only_never_cuts_but_stops_everything_on_term(self):
        """検証・レビューに付ける見張り：動きがなくても止めず、合図が来たら、孫が残した孤児まで止める。"""
        p = self.talk("g=subprocess.Popen([PY,'-c','import subprocess,sys,time; time.sleep(1); "
                      "subprocess.Popen([\"/bin/sh\",\"-c\",\"/bin/sh -c \\\\\"$0\\\\\" sh \\\\\"$1\\\\\" & sleep 0.3\",sys.argv[1],sys.argv[2]]).wait(); "
                      "time.sleep(60)',LOOP,D+'/deep.pid'],stdout=out,start_new_session=True); g.wait()")
        self.mark = self.dir / "mark"
        w = subprocess.Popen([str(WATCH), "--pid", str(p.pid), "--log", str(self.log), "--mark", str(self.mark),
                              "--token", self.token, "--idle", "1", "--max", "1", "--stop-only"])
        self.addCleanup(lambda: (w.kill(), w.wait()))
        deep = self.pid("deep")
        time.sleep(6)
        self.assertIsNone(p.poll()), self.assertIsNone(w.poll())
        w.terminate()
        self.assertEqual(w.wait(timeout=15), 0)
        p.wait(timeout=5)
        self.assertGone(deep)
        self.assertFalse(self.mark.exists())

    def test_usr1_only_ends_the_watch(self):
        p = self.talk("a=loop('a',start_new_session=True); time.sleep(60)")
        w = self.watch(p, idle=60)
        a = self.pid("a")
        time.sleep(1)
        w.send_signal(signal.SIGUSR1)
        w.wait(timeout=10)
        self.assertTrue(alive(a))
        self.assertIsNone(p.poll())


class ReusedPidTest(unittest.TestCase):
    """PID・グループ番号の使い回し（実際には起こせないので、プロセスの表を作って渡す）。"""

    def setUp(self):
        from importlib.machinery import SourceFileLoader
        import importlib.util
        old, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            spec = importlib.util.spec_from_loader("relay_watch", SourceFileLoader("relay_watch", str(WATCH)))
            self.m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.m)
        finally:
            sys.dont_write_bytecode = old

    def table(self, *rows):
        return {pid: self.m.Proc(ppid, pgid, start, "x") for pid, ppid, pgid, start in rows}

    def test_reused_numbers_are_not_ours(self):
        base = ((10, 1, 5, 100), (900000, 1, 900000, 1))
        t = self.m.Tracker(10, 100)
        t.update(self.table(*base, (20, 10, 20, 110), (21, 20, 20, 111)))
        self.assertEqual(t.ours, {20: 110, 21: 111})
        # 20 が消えて別のプロセスが 20 番になった。21 は孤児だが元のまま
        t.update(self.table(*base, (20, 1, 20, 500), (21, 1, 99, 111), (22, 20, 20, 501)))
        self.assertEqual(t.ours, {21: 111})

    def test_group_is_forgotten_once_empty(self):
        base = ((10, 1, 5, 100),)
        t = self.m.Tracker(10, 100)
        t.update(self.table(*base, (20, 10, 20, 110)))
        t.update(self.table(*base, (23, 1, 20, 120)))   # 先頭が消えて残った孤児
        self.assertEqual(t.ours, {23: 120})
        t.update(self.table(*base))
        t.update(self.table(*base, (30, 1, 20, 900)))   # 空になったあとに同じ番号のグループができた
        self.assertEqual(t.ours, {})

    def test_relay_group_is_never_ours(self):
        t = self.m.Tracker(10, 100)
        t.update(self.table((10, 1, 5, 100), (5, 1, 5, 50), (6, 5, 5, 60)))
        self.assertEqual(t.ours, {})


STUB = """#!/usr/bin/env python3
import json, os, pathlib, re, signal, subprocess, sys, time
D = pathlib.Path(os.environ["TEST_DIR"])
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
with (D / "prompts.jsonl").open("a") as f: f.write(json.dumps(prompt) + "\\n")
nth = len((D / "prompts.jsonl").read_text().splitlines())
lane = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?(Q\\d+|inbox)", prompt, re.M).group(1)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-" + item}), flush=True)
def result(): print(%r, flush=True)
def finish():
    (lane / "done.md").write_text(f"- {item} 済んだ\\n")
    (lane / "state").write_text("CONTINUE\\n")
def loop(name):
    return subprocess.Popen(["/bin/sh", "-c", %r, "sh", str(D / (name + ".pid"))], stdout=subprocess.DEVNULL, start_new_session=True)
""" % (RESULT, LOOP)


class RelayBase(Base):
    """agent-relay ごと動かす土台（tests/test_item_failure.py も使う）。"""

    def project(self, body, items=("Q01",), **extra):
        repo, self.proj = self.dir / "repo", self.dir / "home" / "demo"
        repo.mkdir(), self.proj.mkdir(parents=True)
        self.env = dict(os.environ, AGENT_RELAY_HOME=str(self.dir / "home"), CLAUDE_BIN=str(self.dir / "claude"),
                        TEST_DIR=str(self.dir), POLL_INTERVAL="1", BACKOFF_SEC="1800", MAX_FAILS="2", IDLE_KILL="2",
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", **extra)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo)]
        for a in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(git + a, check=True, env=self.env)
        (self.proj / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\nLANE_ROOT="{self.dir}/lanes"\n')
        todo = "".join(f"- {i} 項目\n" for i in items)
        (self.proj / "queue.md").write_text(f"次の番号：Q90\n\n## 次にやる\n{todo}\n## 済んだもの\n")
        (self.dir / "claude").write_text(STUB + body)
        (self.dir / "claude").chmod(0o755)

    def start(self, count="3"):
        f = (self.dir / "out").open("w")
        self.addCleanup(f.close)
        p = subprocess.Popen([str(RELAY), "demo", count], env=self.env, stdout=f, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: (p.terminate(), p.wait(timeout=30)) if p.poll() is None else None)
        return p

    def out(self):
        return (self.dir / "out").read_text(errors="replace")

    def prompts(self):
        return [json.loads(x) for x in (self.dir / "prompts.jsonl").read_text().splitlines()]


class RelayTest(RelayBase):
    """止めた理由・待ち時間・起こし直しを確かめる。"""

    def test_long_background_test_completes_in_one_run(self):
        self.project("result()\nsubprocess.run([sys.executable,'-c',%r,str(D/'b.pid'),'7'])\nfinish(); result()\n" % BUSY)
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), 1)
        self.assertNotIn("起こし直す", self.out())

    def test_cut_wait_restarts_at_once_with_the_real_reason(self):
        self.project("if nth == 1:\n    result(); loop('w').wait()\ntime.sleep(3)\nfinish(); result()\n")
        p = self.start("1")
        w = self.pid("w")
        wait_for(lambda: len(self.prompts()) == 2)
        st = subprocess.run([str(RELAY), "demo", "status"], env=self.env, capture_output=True, text=True).stdout
        self.assertIn("起こし直し1回", st)
        self.assertEqual(p.wait(timeout=60), 0, self.out())   # BACKOFF_SEC=1800 を待てば時間切れになる
        self.assertGone(w)
        self.assertEqual(len(self.prompts()), 2)
        self.assertIn("見張りが止めた", self.prompts()[1])
        self.assertIn("待たずに続きから起こし直す", self.out())
        self.assertNotIn("使用量の上限", self.out())
        self.assertNotIn("no such file", self.out())
        self.assertFalse((self.proj / "backoff").exists())
        self.assertFalse((self.proj / "lanes/1/idle_kills").exists())

    def test_cut_after_state_was_written_counts_as_done(self):
        """state を書き終えた会話に待つだけのループが残ったときは、今までどおり完了にする。"""
        self.project("finish(); result(); loop('w').wait()\n")
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertGone(self.pid("w"))
        self.assertEqual(len(self.prompts()), 1)
        self.assertIn("Q01 済んだ", (self.proj / "queue.md").read_text())

    def test_other_lane_is_left_alone(self):
        self.project("if item == 'Q01':\n    if not (D/'cut').exists():\n        (D/'cut').touch(); result(); loop('w').wait()\n"
                     "else:\n    result(); subprocess.run([sys.executable,'-c',%r,str(D/'b.pid'),'9'],check=True)\n"
                     "finish(); result()\n" % BUSY, items=("Q01", "Q02"))
        with (self.proj / "config").open("a") as f:
            f.write("LANES=2\n")
        p = self.start("2")
        w, b = self.pid("w"), self.pid("b")
        self.assertGone_later(w)
        self.assertTrue(alive(b), "ほかのレーンの作業まで止めた")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), 3, self.out())

    def assertGone_later(self, pid):
        wait_for(lambda: not alive(pid), 20, "待つだけのループが止まらない")

    def test_later_failure_is_not_blamed_on_the_cut(self):
        """state を書いたあとに見張りが止めた区切りで、続くレビューが一時失敗したら、ふつうの一時失敗として扱う。"""
        self.project("open('a.txt','w').write('x')\n"
                     "for a in (['add','a.txt'],['-c','user.name=t','-c','user.email=t@example.invalid','commit','-qm','x']): subprocess.run(['git']+a,check=True)\n"
                     "finish(); result(); loop('w').wait()\n")
        with (self.proj / "config").open("a") as f:
            f.write('REVIEW_BACKEND=codex\nCODE_PATHS="a.txt"\n')
        codex = self.dir / "codex"
        codex.write_text("#!/bin/sh\necho 'usage limit' >&2\nexit 1\n")
        codex.chmod(0o755)
        self.env["CODEX_BIN"] = str(codex)
        p = self.start()
        wait_for(lambda: "待ってやり直す" in self.out(), 40, "一時失敗にならない")
        self.assertIn("終了コード 0", self.out())
        self.assertNotIn("外から止められた", self.out())
        (self.proj / "stop").touch()
        self.assertEqual(p.wait(timeout=30), 4)

    def test_repeated_cut_stops_only_the_item(self):
        self.project("result(); loop('w').wait()\n")
        p = self.start()
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), 2)
        self.assertRegex((self.proj / "queue.md").read_text(), r"## 止めたもの[^#]*Q01[^#]*2回[^#]*見張りが止めた")
        self.assertNotIn("使用量", self.out())
        st = subprocess.run([str(RELAY), "demo", "status"], env=self.env, capture_output=True, text=True).stdout
        self.assertIn("見張りが止めた", st)

    def test_cap_reason(self):
        self.project("result(); subprocess.run([sys.executable,'-c',%r,str(D/'b.pid'),'60'])\n" % BUSY,
                     IDLE_KILL_MAX="4", )
        self.env["MAX_FAILS"] = "1"
        p = self.start()
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertGone(self.pid("b"))
        self.assertIn("上限（IDLE_KILL_MAX）", (self.proj / "queue.md").read_text())

    def test_unmarked_143_still_backs_off_without_blaming_usage(self):
        self.project("sys.exit(143)\n")
        p = self.start()
        wait_for(lambda: (self.proj / "backoff").exists())
        wait_for(lambda: "待ってやり直す" in self.out())
        self.assertIn("外から止められた", self.out())
        self.assertNotIn("使用量の上限", self.out())
        (self.proj / "stop").touch()
        self.assertEqual(p.wait(timeout=30), 4)

    def test_other_failure_still_backs_off(self):
        self.project("sys.exit(1)\n")
        p = self.start()
        wait_for(lambda: "使用量の上限かもしれない" in self.out())
        self.assertTrue((self.proj / "backoff").exists())
        (self.proj / "stop").touch()
        self.assertEqual(p.wait(timeout=30), 4)

    def test_stop_flag_during_cut_stops_without_restart(self):
        self.project("result(); loop('w').wait()\n")
        p = self.start()
        w = self.pid("w")
        (self.proj / "stop").write_text("now\n")
        self.assertEqual(p.wait(timeout=60), 4, self.out())
        self.assertGone(w)
        self.assertEqual(len(self.prompts()), 1)
        self.assertFalse((self.proj / "backoff").exists())

    def test_terminating_relay_leaves_no_orphans(self):
        self.project("result(); loop('w'); subprocess.Popen(['/bin/sh','-c','/bin/sh -c \"$0\" sh \"$1\" & sleep 0.3',%r,"
                     "str(D/'orphan.pid')],stdout=subprocess.DEVNULL,start_new_session=True).wait(); time.sleep(60)\n" % LOOP)
        self.env["IDLE_KILL"] = "60"
        p = self.start()
        pids = [self.pid("w"), self.pid("orphan")]
        time.sleep(1.5)
        p.terminate()
        p.wait(timeout=20)
        for x in pids:
            self.assertGone(x)


if __name__ == "__main__":
    unittest.main()
