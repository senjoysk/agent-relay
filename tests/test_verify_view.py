"""検証の表示（dashboard/verify_view.py）を合成ログで確認する。集計は bin/verify-dups と一致し、記録のない案件は推測値を出さない。"""
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root/'dashboard'))
import verify_view as vv  # noqa: E402


def meta(d, n, sec, iid='i1', rev='r1', wt='/w/1'):
    d.mkdir(parents=True, exist_ok=True)
    (d/f'{n}.meta').write_text(
        f'project=p\nworktree={wt}\nrevision={rev}\nattempt={n}\nexit=1\nseconds={sec}\n'
        + (f'input_id={iid}\n' if iid is not None else ''))


class View(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.dir = Path(t.name); (self.dir/'log').mkdir()

    def test_no_records_shows_no_numbers(self):
        h = vv.render(str(self.dir))
        self.assertIn('検証の記録がない', h)
        self.assertNotIn('class="c"', h)
        self.assertNotIn('0組', h)

    def test_no_log_dir_same_as_no_records(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIn('検証の記録がない', vv.render(t))

    def test_matches_aggregate_with_known_duplicate(self):
        L = self.dir/'log'
        meta(L/'verify-L1.a', 1, 60); meta(L/'verify-L1.a', 2, 120)   # 既知の重複1組（省ける60秒）
        meta(L/'verify-L1.b', 1, 30, rev='r2')
        h = vv.render(str(self.dir))
        self.assertIn('<details><summary>', h)      # 既定は折りたたむ（open なし）
        self.assertNotIn('<details open', h)
        self.assertIn('</details>', h)
        self.assertIn('実行 3回 ／ 合計 3.5分 ／ 重複候補 1組', h)
        self.assertIn('<b>3</b><span>検証の実行回数', h)
        self.assertIn('<b>3.5分</b>', h)           # 210秒
        self.assertIn('<b>1組</b>', h)
        self.assertIn('省ける可能性 1 回・1.0分', h)

    def test_zero_pairs_distinct_from_indeterminate(self):
        L = self.dir/'log'
        meta(L/'verify-L1.a', 1, 6); meta(L/'verify-L1.b', 1, 6, iid='i2')
        self.assertIn('<b>0組</b>', vv.render(str(self.dir)))
        for f in L.glob('*/*.meta'): f.write_text(f.read_text().replace('input_id=i1\n', '').replace('input_id=i2\n', ''))
        h = vv.render(str(self.dir))
        self.assertIn('判定不能', h); self.assertNotIn('0組', h)

    def test_unreadable_only_is_distinct(self):
        d = self.dir/'log'/'verify-L1.a'; d.mkdir(); (d/'1.meta').write_text('garbage\n')
        h = vv.render(str(self.dir))
        self.assertIn('読めない記録 1 件', h); self.assertNotIn('<small>検証の記録がない', h); self.assertNotIn('class="c"', h)

    def test_duplicate_with_indeterminate_and_unreadable_note(self):
        L = self.dir/'log'
        meta(L/'verify-L1.a', 1, 6); meta(L/'verify-L1.a', 2, 6); meta(L/'verify-L1.b', 1, 6, iid=None)
        (L/'verify-L1.b'/'2.meta').write_text('garbage\n')
        h = vv.render(str(self.dir))
        self.assertIn('<b>1組</b>', h); self.assertIn('判定不能の回数', h); self.assertIn('読めない記録 1 件', h)

    def test_aggregate_failure_is_contained(self):
        orig = vv._load
        vv._load = lambda: (_ for _ in ()).throw(RuntimeError('/secret'))
        self.addCleanup(setattr, vv, '_load', orig)
        h = vv.render(str(self.dir))
        self.assertIn('読めなかった', h); self.assertNotIn('secret', h)

    def test_hides_raw_values(self):
        L = self.dir/'log'
        meta(L/'verify-L1.a', 1, 6, wt='/secret/path'); meta(L/'verify-L1.a', 2, 6, wt='/secret/path')
        h = vv.render(str(self.dir))
        for w in ('secret', 'i1', 'r1'): self.assertNotIn(w, h)

    def test_build_page_includes_section_and_existing_project_unaffected(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t)/'home'; proj = home/'proj'; repo = Path(t)/'repo'
            proj.mkdir(parents=True); repo.mkdir()
            (proj/'config').write_text(f'REPO="{repo}"\nLANES=1\n')
            (proj/'queue.md').write_text('次の番号：Q10\n\n## 次にやる\n- Q01 x\n\n## 済んだもの\n')
            (proj/'dashboard.json').write_text(json.dumps({'title': 'demo', 'goal': 'g', 'scope': []}))
            env = dict(os.environ, AGENT_RELAY_HOME=str(home))
            def build():
                r = subprocess.run([sys.executable, str(root/'dashboard/build.py'), 'proj'], env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                return (proj/'dashboard.html').read_text()
            h = build()
            self.assertIn('検証の記録がない', h)           # ログなしの既存案件：推測値なし
            meta(proj/'log'/'verify-L1.a', 1, 60); meta(proj/'log'/'verify-L1.a', 2, 60)
            h = build()
            self.assertIn('<b>1組</b>', h)
            self.assertEqual(len(re.findall('<h2>検証</h2>', h)), 1)
            self.assertFalse(any(n.endswith('.tmp') for n in {p.name for p in proj.rglob('*')}))

if __name__ == '__main__': unittest.main()
