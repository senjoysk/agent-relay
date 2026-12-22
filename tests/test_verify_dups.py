"""合成ログで verify-dups を検証する。既知の重複だけを報告し、別worktree・別入力・条件不明は一致扱いしない。"""
import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

root = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('verify_dups', str(root/'bin/verify-dups'))
spec = importlib.util.spec_from_loader('verify_dups', loader)
vd = importlib.util.module_from_spec(spec); loader.exec_module(vd)

class Dups(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.log = Path(t.name)

    def add(self, folder, n, sec=2.0, project='p', wt='/w/1', rev='r1', iid='i1', raw=None):
        d = self.log/folder; d.mkdir(exist_ok=True)
        body = raw if raw is not None else (
            f'project={project}\nworktree={wt}\nrevision={rev}\nattempt={n}\nexit=1\nseconds={sec}\n'
            + (f'input_id={iid}\n' if iid is not None else ''))
        (d/f'{n}.meta').write_text(body)

    def test_no_records_vs_empty(self):
        self.assertFalse(vd.aggregate(self.log/'none')['has_records'])
        self.assertFalse(vd.aggregate(self.log)['has_records'])

    def test_known_duplicate_only(self):
        self.add('verify-L1.a', 1, 3); self.add('verify-L1.a', 2, 5)   # 既知の重複
        self.add('verify-L1.b', 1, rev='r2')                           # 別revision
        self.add('verify-L2.c', 1, wt='/w/2')                          # 別worktree
        self.add('verify-L1.d', 1, iid='i2')                           # 別入力
        self.add('verify-L1.e', 1, project='q')                        # 別案件
        r = vd.aggregate(self.log)
        self.assertEqual((r['attempts'], r['duplicate_groups'], r['redundant_runs']), (6, 1, 1))
        self.assertAlmostEqual(r['redundant_seconds'], 3)

    def test_unknown_condition_never_matches(self):
        self.add('verify-L1.a', 1, iid=None); self.add('verify-L1.a', 2, iid=None)  # 旧記録
        self.add('verify-L1.b', 1, iid=''); self.add('verify-L1.b', 2, iid='bad id;rm')
        r = vd.aggregate(self.log)
        self.assertEqual((r['indeterminate'], r['determinable'], r['duplicate_groups']), (4, 0, 0))

    def test_unreadable_not_counted(self):
        self.add('verify-L1.a', 1, raw='garbage\n'); self.add('verify-L1.a', 2)
        r = vd.aggregate(self.log)
        self.assertEqual((r['attempts'], r['unreadable']), (1, 1))

    def test_output_hides_raw_values(self):
        self.add('verify-L1.a', 1, wt='/secret/path'); self.add('verify-L1.a', 2, wt='/secret/path')
        import subprocess as sp
        o = sp.run(['python3', '-I', str(root/'bin/verify-dups'), str(self.log)], capture_output=True, text=True).stdout
        self.assertIn('重複候補 1 組', o)
        for w in ('secret', 'i1', 'r1'): self.assertNotIn(w, o)

if __name__ == '__main__': unittest.main()
