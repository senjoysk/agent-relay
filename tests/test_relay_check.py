"""relay-check の軽量テスト（スタブ・一時領域のみ。実DB・外部サービスは使わない）。
Q03 相当の失敗（模擬）を、直接2回実行した場合と run＋show 2回で比べ、起動数 2→1 を実測する。"""
import os, stat, subprocess, sys, tempfile, unittest
from pathlib import Path

BIN = str(Path(__file__).resolve().parents[1]/'bin/relay-check')

class Check(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.tmp = self.root/'tmp'; self.tmp.mkdir()
        self.wt_a = self.mkrepo('a'); self.wt_b = self.mkrepo('b')
        self.counter = self.root/'count'
        self.stub = self.root/'stub.py'   # 起動のたびに記録し、MODE に応じて失敗/成功する模擬検証
        self.stub.write_text(
            'import os,sys\nopen(%r,"a").write("x")\n'
            'if os.environ.get("MODE")=="fail":\n'
            '    print("test_q03 ... FAIL: AssertionError: dashboard missing");print("noise 1");sys.stderr.write("err line\\n");sys.exit(3)\n'
            'print("all ok")\n' % str(self.counter))

    def mkrepo(self, n):
        d = self.root/n; d.mkdir()
        g = lambda *a: subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', *a], cwd=d, check=True, capture_output=True,
                                      env={**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'})
        g('init', '-q'); g('commit', '-q', '--allow-empty', '-m', 'i')
        return d

    def rc(self, *args, cwd=None, mode='fail', tmp=None):
        env = {**os.environ, 'RELAY_TMP': str(tmp or self.tmp), 'RELAY_NAME': 'p', 'RELAY_LANE': '1', 'MODE': mode}
        return subprocess.run([sys.executable, BIN, *args], cwd=cwd or self.wt_a, env=env, capture_output=True, text=True)

    def launches(self):
        return len(self.counter.read_text()) if self.counter.exists() else 0

    def run_stub(self, **kw):
        return self.rc('run', sys.executable, str(self.stub), **kw)

    def rid(self, r):
        return r.stdout.split('id=')[1].split()[0]

    def test_launch_count_2_to_1_and_exit_code(self):
        env = {**os.environ, 'MODE': 'fail'}
        for _ in range(2):   # 従来: 出力確認のたびに再実行
            self.assertEqual(subprocess.run([sys.executable, str(self.stub)], env=env, capture_output=True).returncode, 3)
        direct = self.launches(); self.counter.write_text('')
        r = self.run_stub()
        self.assertEqual(r.returncode, 3)                    # 元の終了値を保つ
        self.assertIn('FAIL', r.stdout); self.assertIn('AssertionError', r.stdout)
        a = self.rc('show', '--grep', 'AssertionError'); b = self.rc('show', '--tail', '3')
        self.assertEqual((a.returncode, b.returncode), (0, 0))
        self.assertIn('dashboard missing', a.stdout); self.assertIn('err line', b.stdout)
        self.assertEqual((direct, self.launches()), (2, 1))   # 起動 2→1

    def test_fixed_run_launches_again_no_cache(self):
        self.run_stub(); self.assertEqual(self.launches(), 1)
        r = self.run_stub(mode='ok'); self.assertEqual(r.returncode, 0); self.assertEqual(self.launches(), 2)
        self.assertIn('OK', r.stdout)
        self.run_stub(mode='ok'); self.assertEqual(self.launches(), 3)   # 同条件でも毎回起動

    def test_meta_private_no_plain_args(self):
        r = self.run_stub(); d = self.tmp/'relay-check'/self.rid(r)
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        for f in ('log', 'meta.json'): self.assertEqual(stat.S_IMODE((d/f).stat().st_mode), 0o600)
        meta = (d/'meta.json').read_text()
        for k in ('exit', 'seconds', 'child_cpu_seconds', 'commit', 'argv_digest', 'project', 'lane', 'worktree'):
            self.assertIn(k, meta)
        self.assertNotIn('stub.py', meta); self.assertNotIn(str(self.root), meta)
        self.assertIn('err line', (d/'log').read_text())    # 標準出力・エラー両方の全文

    def test_no_shell_reinterpretation(self):
        r = self.rc('run', sys.executable, '-c', 'import sys;print(sys.argv[1]);sys.exit(0)', '$(echo X); a|b')
        self.assertEqual(r.returncode, 0)
        out = self.rc('show', '--grep', 'echo').stdout
        self.assertIn('$(echo X); a|b', out)

    def test_separate_worktree_isolated(self):
        ra = self.run_stub(cwd=self.wt_a)
        self.assertEqual(self.rc('show', cwd=self.wt_b).returncode, 2)             # B には記録なし
        self.assertEqual(self.rc('show', self.rid(ra), cwd=self.wt_b).returncode, 2)   # ID指定でも読ませない
        rb = self.run_stub(cwd=self.wt_b)
        self.assertIn(self.rid(rb), self.rc('show', cwd=self.wt_b).stdout)
        self.assertIn(self.rid(ra), self.rc('show', cwd=self.wt_a).stdout)

    def test_other_item_lane_and_traversal(self):
        r = self.run_stub()
        other = self.root/'tmp2'; other.mkdir()
        self.assertEqual(self.rc('show', tmp=other).returncode, 2)                 # 別項目（別RELAY_TMP）
        env = {**os.environ, 'RELAY_TMP': str(self.tmp), 'RELAY_NAME': 'p', 'RELAY_LANE': '2'}
        self.assertEqual(subprocess.run([sys.executable, BIN, 'show', self.rid(r)], cwd=self.wt_a, env=env, capture_output=True).returncode, 2)
        for bad in ('../x', '..', '/etc/passwd', 'a/b'):
            self.assertEqual(self.rc('show', bad).returncode, 2)

    def test_incomplete_refused_and_ambiguous_prefix(self):
        r = self.run_stub(); rid = self.rid(r)
        d = self.tmp/'relay-check'/rid
        import json; m = json.loads((d/'meta.json').read_text()); m.update(status='running', started=m['started']+100)
        (d/'meta.json').write_text(json.dumps(m))
        self.assertEqual(self.rc('show').returncode, 2); self.assertIn('未完了', self.rc('show').stderr)
        self.assertEqual(self.rc('show', rid).returncode, 2)
        m['status'] = 'done'; (d/'meta.json').write_text(json.dumps(m))
        r2 = self.run_stub()
        self.assertEqual(self.rc('show', rid[:4]).returncode, 2)                   # 同じ日付の先頭だけ → 曖昧
        self.assertIn('曖昧', self.rc('show', rid[:4]).stderr)

    def test_missing_command_and_signal_codes(self):
        self.assertEqual(self.rc('run', 'no-such-cmd-xyz').returncode, 127)
        r = self.rc('run', sys.executable, '-c', 'import os,signal;os.kill(os.getpid(),signal.SIGTERM)')
        self.assertEqual(r.returncode, 128 + 15)

    def test_grep_no_match_and_symlink_log(self):
        r = self.run_stub(); rid = self.rid(r)
        self.assertEqual(self.rc('show', '--grep', 'zzz-none').returncode, 1)
        self.assertEqual(self.rc('show', '--grep', '(').returncode, 2)
        d = self.tmp/'relay-check'/rid
        secret = self.root/'secret'; secret.write_text('S')
        (d/'l2').symlink_to(secret); os.replace(d/'l2', d/'log')
        self.assertEqual(self.rc('show', rid).returncode, 2)

    def test_store_symlink_rejected_before_chmod_write_launch(self):
        # 保存ルート relay-check がリンクなら、chmod・書き込み・子起動の前に拒否し、リンク先は不変
        target = self.root/'elsewhere'; target.mkdir(); os.chmod(target, 0o755)
        (self.tmp/'relay-check').symlink_to(target)
        r = self.run_stub(mode='ok')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.launches(), 0)
        self.assertEqual(os.listdir(target), [])
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o755)

    def test_meta_tmp_symlink_not_followed(self):
        # 既存の meta.json.tmp がリンクでも、リンク先へ書かない
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader('rc_mod', BIN)
        spec = importlib.util.spec_from_loader('rc_mod', loader); mod = importlib.util.module_from_spec(spec); loader.exec_module(mod)
        d = self.root/'rundir'; d.mkdir()
        victim = self.root/'victim'; victim.write_text('KEEP')
        (d/'meta.json.tmp').symlink_to(victim)
        mod.write_meta(d, {'id': 'x'})
        self.assertEqual(victim.read_text(), 'KEEP')
        self.assertIn('"id"', (d/'meta.json').read_text())

if __name__ == '__main__':
    unittest.main()
