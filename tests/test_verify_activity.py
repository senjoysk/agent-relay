"""検証中の最終出力時刻（会話ログと別）を、CLI(status) と dashboard(now.py) が同じ判定で出すこと。合成ログ・一時領域のみ。"""
import contextlib, datetime, importlib.machinery, importlib.util, io, json, os, pathlib, sys, tempfile, time, unittest
from types import SimpleNamespace

for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
import now as relay_now  # noqa: E402
import verify_activity as va  # noqa: E402


def load_service():
    loader = importlib.machinery.SourceFileLoader("relay_service_t", str(ROOT / "bin" / "relay-service"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("relay_service_t", loader))
    loader.exec_module(mod)
    return mod


class VerifyActivity(unittest.TestCase):
    NOW = 1_800_000_000

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = pathlib.Path(t.name).resolve()
        self.proj = self.home / "proj"
        self.ld = self.proj / "lanes" / "1"
        (self.proj / "log").mkdir(parents=True)
        self.ld.mkdir(parents=True)
        (self.proj / "config").write_text('REPO="/nonexistent"\nMODEL=sonnet\nLANES=1\n')
        (self.proj / "queue.md").write_text("## 次にやる\n- Q10 稼働中\n\n## 済んだもの\n")
        (self.proj / "running.pid").write_text(f"{os.getpid()}\n")
        for k, v in (("pid", f"{os.getpid()}"), ("item", "Q10"), ("phase", "merging"), ("model", "sonnet")):
            (self.ld / k).write_text(v + "\n")
        self.conv = self.proj / "log" / "20261219-120000-L1.jsonl"
        self.conv.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "x"}]}}) + "\n")
        (self.ld / "logs").write_text(f"{self.conv}\n")
        os.utime(self.conv, (self.NOW - 420, self.NOW - 420))  # 会話ログは7分前
        # 取り込み開始（phase）は実時刻より前＝セッションより古い。テストの NOW は仮想時刻なので phase は実時刻基準で置く
        self.phase_t = time.time() - 600
        for f in ("phase", "pid"):
            os.utime(self.ld / f, (self.phase_t, self.phase_t))

    def session(self, attempt=1, text="out\n", age=10, name="verify-L1.AbC12345"):
        d = self.proj / "log" / name
        d.mkdir(exist_ok=True)
        p = d / f"{attempt}.log"
        p.write_text(text)
        os.utime(p, (self.NOW - age, self.NOW - age))
        return p

    def marker(self, log, item="Q10", lane="1", attempt="1", mtime=None):
        m = self.ld / "verify_active"
        m.write_text(f"item={item}\nlane={lane}\nattempt={attempt}\nlog={log}\n")
        t = self.phase_t + 100 if mtime is None else mtime
        os.utime(m, (t, t))

    def cur(self, running=True, phase="merging", item="Q10"):
        return va.current(str(self.proj), 1, item, phase, running)

    def cli(self):
        svc = load_service()
        svc.verify_process = lambda *a, **k: True
        svc.now_epoch = lambda: self.NOW
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            svc.cmd_status(SimpleNamespace(home=str(self.home), project="proj", json=False))
        return [l for l in out.getvalue().splitlines() if l.startswith("レーン1")][0]

    def dash(self):
        return relay_now.snapshot(str(self.proj), now=datetime.datetime.fromtimestamp(self.NOW))["lanes"][0]

    def test_old_conversation_touched_after_dispatch(self):
        self.marker(self.session())
        old = self.conv.with_name("20261218-120000-L1.jsonl")
        old.write_text("{}\n")
        os.utime(old, (self.NOW - 1, self.NOW - 1))
        self.assertIn("会話ログ 7分前", self.cli())
        self.assertEqual(self.dash()["idle_min"], 7)
        (self.ld / "logs").write_text("")
        self.assertNotIn("1秒前", self.cli())
        self.assertNotIn("idle_min", self.dash())

    def test_invalid_marker_cannot_reenter_as_legacy(self):
        self.marker(self.session(), item="Q11")
        self.assertIsNone(self.cur())
        self.assertNotIn("検証中", self.cli())
        self.assertNotIn("verifying", self.dash())

    def test_marker_cli_and_dashboard_agree(self):
        self.marker(self.session())
        line = self.cli()
        self.assertIn("検証中（試行1）・検証の最終出力 10秒前・会話ログ 7分前", line)
        self.assertNotIn("最後の動き", line)
        lane = self.dash()
        self.assertEqual((lane["verifying"], lane["verify_out_sec"], lane["idle_min"], lane["verify_source"]), (True, 10, 7, "marker"))

    def test_legacy_unique_session_after_phase_start(self):
        self.session()
        i = self.cur()
        self.assertEqual((i["source"], i["attempt"]), ("legacy", 1))
        self.assertIn("検証の最終出力 10秒前・会話ログ 7分前", self.cli())
        self.assertEqual(self.dash()["verify_out_sec"], 10)

    def test_legacy_unknown_falls_back_to_conversation_time(self):
        self.session()
        self.session(name="verify-L1.Zz999999")  # 現試行が一意でない
        self.assertIsNone(self.cur())
        self.assertIn("会話ログ 7分前", self.cli())
        self.assertNotIn("verifying", self.dash())

    def test_legacy_ignores_old_finished_and_other_lane(self):
        d = self.session().parent
        os.utime(self.ld / "phase", (time.time() + 5, time.time() + 5))  # 取り込み開始がセッションより後
        self.assertIsNone(self.cur())
        os.utime(self.ld / "phase", (self.phase_t, self.phase_t))
        (d / "1.meta").write_text("exit=1\n")  # 1回目は終了済み・2回目はまだ
        self.assertIsNone(self.cur())
        self.session(attempt=2, age=3)
        self.assertEqual(self.cur()["attempt"], 2)
        (self.proj / "log" / "verify-L2.Other0001").mkdir()
        self.assertEqual(self.cur()["attempt"], 2)

    def test_marker_rejects_other_item_lane_attempt_stale(self):
        p = self.session()
        (self.proj / "log" / "verify-L1.AbC12345" / "2.log").write_text("x")
        for kw in ({"item": "Q11"}, {"lane": "2"}, {"attempt": "2"}, {"mtime": self.phase_t - 100}):
            self.marker(p, **kw)
            m = va._marker(str(self.proj), 1, "Q10", self.phase_t)
            self.assertIsNone(m, kw)
        self.marker(p)
        self.assertEqual(va._marker(str(self.proj), 1, "Q10", self.phase_t)["source"], "marker")
        (self.ld / "verify_active").write_text("")  # 終了後（空）
        self.assertIsNone(va._marker(str(self.proj), 1, "Q10", self.phase_t))

    def test_marker_before_resume_is_ignored(self):
        self.marker(self.session())
        os.utime(self.ld / "pid", (time.time() + 5, time.time() + 5))  # 再開で pid が書き直された
        self.assertIsNone(self.cur())

    def test_marker_survives_home_symlink_and_label_matches(self):
        link = self.home / "alias"
        link.symlink_to(self.home)
        self.marker(self.session())
        (self.ld / "verify_active").write_text(((self.ld / "verify_active").read_text()).replace(str(self.home), str(link)))
        self.assertEqual(self.cur()["source"], "marker")
        self.session(age=30)
        self.assertEqual(self.dash()["verify_label"], va.label(self.cur(), self.NOW, self.NOW - 420))

    def test_corrupt_marker_does_not_break(self):
        (self.ld / "verify_active").write_bytes(b"item=\xff\xfe\n")
        self.assertIsNone(va._marker(str(self.proj), 1, "Q10", self.phase_t))
        self.assertIn("lanes", relay_now.snapshot(str(self.proj), now=datetime.datetime.fromtimestamp(self.NOW)))

    def test_not_running_wrong_phase_waiting(self):
        self.marker(self.session())
        self.assertIsNone(self.cur(running=False))
        self.assertIsNone(self.cur(phase="work"))
        self.assertIsNone(self.cur(item=""))
        (self.ld / "phase").write_text("work\n")
        self.assertNotIn("verifying", self.dash())

    def test_empty_log_does_not_inflate_time(self):
        self.marker(self.session(text="", age=2))
        i = self.cur()
        self.assertIsNone(i["out_at"])
        self.assertIn("検証の出力はまだない・会話ログ 7分前", self.cli())
        self.assertIsNone(self.dash()["verify_out_sec"])

    def test_no_raw_output_on_screen(self):
        self.marker(self.session(text="SECRET-TOKEN=abc\n"))
        self.assertNotIn("SECRET", self.cli())
        self.assertNotIn("SECRET", json.dumps(self.dash(), ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
