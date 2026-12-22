"""relay-check の計測メタ（Q71）の軽量テスト。スタブ・一時領域のみ。実DB・外部サービス・claude は使わない。
採否基準: 合成入力で 一致・不明（未設定/失敗/形式違反/変更）・別worktree/cwd・旧版互換 を区別でき、
余分な検証起動がゼロ（検証コマンドの起動数は常に1）で、生の引数・パス・コマンドを残さないこと。"""
import importlib.machinery, importlib.util, json, os, stat, subprocess, sys, tempfile, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

BIN = str(Path(__file__).resolve().parents[1]/'bin/relay-check')

def load():
    loader = importlib.machinery.SourceFileLoader('relay_check_mod', BIN)
    spec = importlib.util.spec_from_loader('relay_check_mod', loader)
    m = importlib.util.module_from_spec(spec); loader.exec_module(m); return m

class Meta(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root = Path(t.name); self.tmp = self.root/'tmp'; self.tmp.mkdir()
        self.wt_a = self.mkrepo('a'); self.wt_b = self.mkrepo('b')
        (self.wt_a/'sub').mkdir()
        self.runs = self.root/'runs'; self.idcalls = self.root/'idcalls'
        self.stub = self.root/'stub.py'
        self.stub.write_text('open(%r,"a").write("x")\nprint("all ok")\n' % str(self.runs))
        self.fail = self.root/'fail_stub.py'
        self.fail.write_text('import sys\nopen(%r,"a").write("x")\nprint("FAIL: AssertionError")\nsys.exit(3)\n' % str(self.runs))

    def mkrepo(self, n):
        d = self.root/n; d.mkdir()
        g = lambda *a: subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', *a], cwd=d, check=True, capture_output=True,
                                      env={**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'})
        g('init', '-q'); g('commit', '-q', '--allow-empty', '-m', 'i')
        return d

    def idcmd(self, body):
        f = self.root/'idcmd.py'; f.write_text('open(%r,"a").write("x")\n%s\n' % (str(self.idcalls), body))
        return f'{sys.executable} {f}'

    def rc(self, *args, cwd=None, idcmd=None):
        env = {k: v for k, v in os.environ.items() if k != 'RELAY_CHECK_INPUT_ID_CMD'}
        env.update(RELAY_TMP=str(self.tmp), RELAY_NAME='p', RELAY_LANE='1')
        if idcmd is not None: env['RELAY_CHECK_INPUT_ID_CMD'] = idcmd
        return subprocess.run([sys.executable, BIN, *args], cwd=cwd or self.wt_a, env=env, capture_output=True, text=True)

    def meta_of(self, r):
        rid = r.stdout.split('id=')[1].split()[0]
        return json.loads((self.tmp/'relay-check'/rid/'meta.json').read_text())

    def count(self, f): return len(f.read_text()) if f.exists() else 0

    def run_stub(self, script=None, **kw):
        r = self.rc('run', sys.executable, str(script or self.stub), **kw); return r, self.meta_of(r)

    # 工程種別は固定語だけ
    def test_step_kind_enum_only(self):
        k = load().step_kind
        cases = {('python3', '-I', 'tests/test_x.py'): 'test', ('python3', '-m', 'unittest'): 'test', ('pytest', '-q'): 'test',
                 ('npm', 'run', 'build'): 'build', ('pnpm', 'lint'): 'lint', ('npm', 'run', 'lint:fix'): 'lint',
                 ('npx', 'vitest', 'run'): 'test', ('dotnet', 'test'): 'test', ('dotnet', 'build'): 'build',
                 ('make',): 'other', ('python3', 'tools/gen.py'): 'other', ('echo', 'SECRET=abc'): 'other', ('npm', 'run'): 'other'}
        for argv, want in cases.items(): self.assertEqual(k(list(argv)), want, argv)

    def test_default_no_scan_and_no_extra_launch(self):
        r, m = self.run_stub()
        self.assertEqual((r.returncode, self.count(self.runs)), (0, 1))
        self.assertEqual((m['input_state'], m['judge_seconds']), ('unset', 0.0)); self.assertNotIn('input_id', m)
        self.assertEqual(m['kind'], 'other'); self.assertEqual(len(r.stdout.strip().splitlines()), 1)   # 出口・要約は維持
        self.assertRegex(r.stdout.strip(), r'^OK id=\S+ exit=0 [0-9.]+s$')

    def test_match_records_id_runs_probe_before_and_after(self):
        r, m = self.run_stub(idcmd=self.idcmd('print("tree-abc123")'))
        self.assertEqual((m['input_state'], m['input_id']), ('match', 'tree-abc123'))
        self.assertEqual((self.count(self.idcalls), self.count(self.runs)), (2, 1))   # 判定は前後1回ずつ・検証は1回だけ
        self.assertGreaterEqual(m['judge_seconds'], 0)

    def test_changed_during_run_is_unknown(self):
        cmd = self.idcmd('import os,time\np=%r\nn=len(open(p).read())\nprint("id-%%d"%%n)' % str(self.idcalls))
        r, m = self.run_stub(idcmd=cmd)
        self.assertEqual(m['input_state'], 'changed'); self.assertNotIn('input_id', m)
        self.assertEqual(self.count(self.runs), 1)

    def test_failed_and_invalid_are_unknown_and_run_still_happens(self):
        r, m = self.run_stub(idcmd=self.idcmd('import sys\nsys.exit(1)'))
        self.assertEqual(m['input_state'], 'failed'); self.assertNotIn('input_id', m)
        self.assertEqual((self.count(self.idcalls), self.count(self.runs)), (1, 1))   # 前で失敗なら後は走らせない
        for body in ('print("/abs/path with space")', 'print("")', 'print("x"*200)'):
            r, m = self.run_stub(idcmd=self.idcmd(body))
            self.assertEqual(m['input_state'], 'invalid'); self.assertNotIn('input_id', m)

    def test_failing_run_keeps_exit_and_summary(self):
        r, m = self.run_stub(script=self.fail, idcmd=self.idcmd('print("same")'))
        self.assertEqual((r.returncode, m['exit'], m['input_state']), (3, 3, 'match'))
        self.assertIn('FAIL id=', r.stdout); self.assertIn('AssertionError', r.stdout)

    def test_cwd_and_worktree_identity(self):
        _, a = self.run_stub(cwd=self.wt_a); _, a2 = self.run_stub(cwd=self.wt_a)
        _, s = self.run_stub(cwd=self.wt_a/'sub'); _, b = self.run_stub(cwd=self.wt_b)
        self.assertEqual(a['cwd_id'], a2['cwd_id'])
        self.assertNotEqual(a['cwd_id'], s['cwd_id']); self.assertNotEqual(a['cwd_rel_id'], s['cwd_rel_id'])   # 別cwd
        self.assertNotEqual(a['cwd_id'], b['cwd_id']); self.assertNotEqual(a['worktree'], b['worktree'])      # 別worktree
        self.assertEqual(a['cwd_rel_id'], b['cwd_rel_id'])                                                    # 相対位置は同じ

    def test_meta_has_no_raw_command_or_paths(self):
        cmd = self.idcmd('print("tree-1")')
        r, m = self.run_stub(idcmd=cmd)
        text = json.dumps(m)
        for raw in (str(self.root), 'stub.py', 'idcmd', sys.executable): self.assertNotIn(raw, text)
        self.assertNotIn('idcmd', r.stdout + r.stderr)

    def test_archive_light_dedup_private_and_old_meta(self):
        self.run_stub(idcmd=self.idcmd('print("tree-1")'))
        store = self.tmp/'relay-check'
        old = store/'20200101T000000Z-aaaaaa'; old.mkdir(); (old/'log').write_text('x')   # 旧版: 計測項目なし
        (old/'meta.json').write_text(json.dumps(dict(id=old.name, status='done', project='p', lane='1', worktree='w', exit=0, seconds=1.5, secret='SHOULD_NOT_COPY')))
        run = store/'20200101T000001Z-bbbbbb'; run.mkdir()
        (run/'meta.json').write_text(json.dumps(dict(id=run.name, status='running', project='p', lane='1', worktree='w')))   # 未完了
        dest = self.root/'proj'/'log'/'relay-check-history'
        env = {**os.environ, 'RELAY_TMP': str(self.tmp)}
        go = lambda: subprocess.run([sys.executable, BIN, 'archive', 'Q71', str(dest)], env=env, capture_output=True, text=True)
        self.assertEqual(go().returncode, 0)
        f = dest/'Q71.jsonl'; rows = [json.loads(l) for l in f.read_text().splitlines()]
        self.assertEqual(len(rows), 2)   # 新しい完了1件＋旧版1件。未完了は含めない
        by = {r['id']: r for r in rows}
        self.assertEqual(by[old.name]['schema'], 1); self.assertNotIn('input_state', by[old.name]); self.assertNotIn('secret', by[old.name])
        new = [r for r in rows if r['id'] != old.name][0]
        self.assertEqual((new['schema'], new['input_state'], new['item']), (2, 'match', 'Q71'))
        self.assertEqual((stat.S_IMODE(dest.stat().st_mode), stat.S_IMODE(f.stat().st_mode)), (0o700, 0o600))
        for raw in (str(self.root), 'stub.py', 'idcmd'): self.assertNotIn(raw, f.read_text())
        self.assertEqual(go().returncode, 0); self.assertEqual(len(f.read_text().splitlines()), 2)   # 2回目は重複しない

    def test_archive_rejects_bad_item_and_symlink_dest(self):
        self.run_stub()
        env = {**os.environ, 'RELAY_TMP': str(self.tmp)}
        bad = subprocess.run([sys.executable, BIN, 'archive', '../x', str(self.root/'d')], env=env, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        target = self.root/'target'; target.mkdir(); link = self.root/'link'; link.symlink_to(target)
        r = subprocess.run([sys.executable, BIN, 'archive', 'Q1', str(link)], env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0); self.assertEqual(list(target.iterdir()), [])

    def test_archive_without_records_is_noop(self):
        env = {**os.environ, 'RELAY_TMP': str(self.tmp)}
        r = subprocess.run([sys.executable, BIN, 'archive', 'Q1', str(self.root/'d')], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0); self.assertFalse((self.root/'d').exists())

    def test_probe_timeout_kills_grandchild_and_is_unknown(self):
        import time
        m = load(); m.INPUT_TIMEOUT = 1
        t = time.monotonic()
        st, v = m.probe_input_once('sleep 30 | cat', str(self.wt_a))   # 孫が stdout を握ったままでも戻る
        self.assertEqual((st, v), ('failed', '')); self.assertLess(time.monotonic() - t, 8)

    def test_after_probe_failure_keeps_exit_and_summary(self):
        # 前は成功・後は失敗する判定でも、終了値・要約・meta（不明）は維持され、検証は1回だけ
        cmd = self.idcmd('import sys\nn=len(open(%r).read())\nsys.exit(0 if n==1 else 1)\nprint("x")' % str(self.idcalls))
        cmd = self.idcmd('import sys\nn=len(open(%r).read())\nif n>1: sys.exit(1)\nprint("same")' % str(self.idcalls))
        r, m = self.run_stub(script=self.fail, idcmd=cmd)
        self.assertEqual((r.returncode, m['exit'], m['status'], m['input_state']), (3, 3, 'done', 'failed'))
        self.assertNotIn('input_id', m); self.assertEqual(self.count(self.runs), 1)

    def test_archive_rejects_tampered_values(self):
        r, m = self.run_stub()
        d = self.tmp/'relay-check'/m['id']
        m.update(commit='/opt/x/secret', kind='TOKEN=abc', cwd_id='/abs/path', input_id='a b c')
        (d/'meta.json').write_text(json.dumps(m))
        dest = self.root/'h'
        env = {**os.environ, 'RELAY_TMP': str(self.tmp)}
        subprocess.run([sys.executable, BIN, 'archive', 'Q9', str(dest)], env=env, check=True)
        row = json.loads((dest/'Q9.jsonl').read_text().splitlines()[0])
        for k in ('commit', 'kind', 'cwd_id', 'input_id'): self.assertNotIn(k, row)
        self.assertNotIn('secret', json.dumps(row))

if __name__ == '__main__':
    unittest.main()
