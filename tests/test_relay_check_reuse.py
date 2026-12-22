"""lint の成功結果の再利用（Q74）の軽量テスト。偽の npm・node と一時領域だけ。実 npm・外部サービス・claude は使わない。
採否基準: 同条件の lint の起動が減り、要約・show・終了値が変わらないこと。変更・不明・直近失敗・改ざんは必ず起動すること。"""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT/'bin/relay-check')
WARNING = 'src/a.js\n  1:1  warning  unused x  no-unused-vars\n'
# 偽 npm: 起動を数え、worktree 外の mode ファイルの指示で失敗・書き換えをする
NPM = '''#!%s
import os,sys
open(%%r,"a").write("x")
mode=open(%%r).read()
print(%%r, end="")
if mode=="write": open("generated.txt","a").write("y")
if mode=="errorline": print("  2:2  error  bad  no-undef")
sys.exit(2 if mode=="fail" else 0)
''' % sys.executable

class Reuse(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        r = self.root = Path(t.name).resolve()
        self.lane = r/'lane'; self.tmp = self.lane/'work'; self.tmp.mkdir(parents=True)
        (self.lane/'relay_item').write_text('Q74\n')
        self.wt = r/'wt'; self.wt.mkdir()
        self.bin = r/'bin'; self.bin.mkdir()
        self.runs = r/'runs'; self.mode = r/'mode'; self.mode.write_text('')
        self.iid = r/'iid'; self.iid.write_text('input-1')
        (self.bin/'npm').write_text(NPM % (str(self.runs), str(self.mode), WARNING))
        (self.bin/'node').write_text('#!/bin/sh\necho v20\n')
        for n in ('npm', 'node'): os.chmod(self.bin/n, 0o755)
        (self.wt/'.gitignore').write_text('node_modules/\n')
        (self.wt/'package.json').write_text('{"scripts":{"lint":"eslint ."}}')
        (self.wt/'package-lock.json').write_text('{}')
        (self.wt/'node_modules').mkdir(); (self.wt/'node_modules/.package-lock.json').write_text('{}')
        self.git('init', '-q'); self.git('add', '.'); self.git('commit', '-q', '-m', 'i')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('RELAY_')}
        self.env.update(RELAY_TMP=str(self.tmp), RELAY_NAME='p', RELAY_LANE='1', HOME=str(r),
                        PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
                        RELAY_CHECK_LINT_REUSE='1', RELAY_CHECK_INPUT_ID_CMD=f'cat {self.iid}')

    def git(self, *a):
        subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', '-c', 'user.name=t',
                        '-c', 'user.email=t@example.invalid', *a], cwd=self.wt, check=True, capture_output=True)

    def rc(self, *a, cwd=None, **env):
        e = {**self.env, **env}
        e = {k: v for k, v in e.items() if v is not None}
        return subprocess.run([sys.executable, BIN, *a], cwd=cwd or self.wt, env=e, capture_output=True, text=True)

    def lint(self, *extra, **kw):
        return self.rc('run', 'npm', 'run', 'lint', *extra, **kw)

    def count(self): return len(self.runs.read_text()) if self.runs.exists() else 0

    def rid(self, r): return r.stdout.split('id=')[1].split()[0]

    def rundir(self, r): return self.tmp/'relay-check'/self.rid(r)

    def assert_launches(self, n, **kw):
        before = self.count(); r = self.lint(**kw)
        self.assertEqual(self.count() - before, n, r.stdout + r.stderr)
        self.assertEqual('reused=' in r.stdout, n == 0, r.stdout)
        return r

    def test_reuse_keeps_summary_show_exit_and_counts_history(self):
        a = self.assert_launches(1); b = self.assert_launches(0); c = self.assert_launches(0)
        self.assertEqual((a.returncode, b.returncode), (0, 0))
        self.assertEqual(a.stdout.splitlines()[1:], b.stdout.splitlines()[1:])   # 警告の表示は同じ
        self.assertIn('warn=1', b.stdout); self.assertIn(f'reused={self.rid(a)}', c.stdout)   # 連鎖しても元の実行
        show = self.rc('show'); self.assertEqual(show.returncode, 0)
        self.assertIn('unused x', show.stdout); self.assertIn('再利用', show.stdout)
        self.assertEqual(self.rc('show', self.rid(a)).stdout.splitlines()[1:], show.stdout.splitlines()[1:])
        dest = self.root/'log'/'relay-check-history'
        self.assertEqual(self.rc('archive', 'Q74', str(dest)).returncode, 0)
        rows = [json.loads(l) for l in (dest/'Q74.jsonl').read_text().splitlines()]
        self.assertEqual(sorted(x.get('reused_from', '') for x in rows), ['', self.rid(a), self.rid(a)])
        subprocess.run([sys.executable, str(ROOT/'bin/relay-efficiency'), 'update', str(self.root/'log')], check=True, capture_output=True)
        h = json.loads((self.root/'log/efficiency/summary.json').read_text())['hist']['Q74']
        self.assertEqual((h['runs'], h['reused'], h['repeat_runs']), (1, 2, 0))
        sys.path.insert(0, str(ROOT/'dashboard')); import efficiency_view
        self.assertIn('起動せず再利用 2件', efficiency_view.render(str(self.root)))

    def test_default_and_other_commands_always_run(self):
        for env in ({'RELAY_CHECK_LINT_REUSE': None}, {'RELAY_CHECK_LINT_REUSE': '0'}, {'RELAY_CHECK_INPUT_ID_CMD': None}):
            self.assert_launches(1, **env); self.assert_launches(1, **env)
        for extra in (('--quiet',), ('--', 'src')):
            n = self.count(); self.lint(*extra); self.lint(*extra); self.assertEqual(self.count() - n, 2)
        n = self.count()
        for _ in range(2): self.rc('run', 'npm', 'test')
        self.assertEqual(self.count() - n, 2)

    def test_changes_run_again(self):
        self.assert_launches(1); self.assert_launches(0)
        def commit():
            self.git('commit', '-q', '--allow-empty', '-m', 'n')
        changes = [
            lambda: self.iid.write_text('input-2'),
            commit,
            lambda: (self.wt/'package.json').write_text('{"scripts":{"lint":"eslint src"}}'),
            lambda: (self.wt/'new.js').write_text('1'),
            lambda: (self.wt/'new.js').write_text('2'),
            lambda: (self.wt/'node_modules/.package-lock.json').write_text('{"a":1}'),
            lambda: (self.wt/'.npmrc').write_text('x=1'),
            lambda: (self.bin/'node').write_text('#!/bin/sh\necho v20\n# v2\n'),
            lambda: (self.lane/'relay_item').write_text('Q75\n'),
        ]
        for i, change in enumerate(changes):
            with self.subTest(i):
                change(); self.assert_launches(1); self.assert_launches(0)
        self.assert_launches(1, SOME_SETTING='x')
        self.assert_launches(1, RELAY_LANE='2')

    def test_tracked_change_subdir_project_and_shim_version(self):
        (self.wt/'a.js').write_text('1'); self.git('add', 'a.js'); self.git('commit', '-q', '-m', 'a')
        self.assert_launches(1); self.assert_launches(0)
        (self.wt/'a.js').write_text('2'); self.assert_launches(1); self.assert_launches(0)   # 追跡ファイルだけの変更
        self.assert_launches(1, RELAY_NAME='other')
        sub = self.wt/'sub'; sub.mkdir(); (sub/'package.json').write_text('{"scripts":{"lint":"eslint ."}}')
        self.assert_launches(1, cwd=sub); self.assert_launches(0, cwd=sub)
        ver = self.root/'ver'; ver.write_text('v20')   # node の実体（shim）は同じで版だけ切り替わる
        (self.bin/'node').write_text(f'#!/bin/sh\ncat {ver}\n')
        self.assert_launches(1); self.assert_launches(0); ver.write_text('v22'); self.assert_launches(1)

    def test_input_changing_during_run_submodule_and_parallel_failure(self):
        n = self.root/'n'
        flip = f'echo x >> {n}; wc -l < {n} | tr -d " "'   # 呼ぶたびに違うID
        self.assert_launches(1, RELAY_CHECK_INPUT_ID_CMD=flip); self.assert_launches(1, RELAY_CHECK_INPUT_ID_CMD=flip)
        a = self.assert_launches(1); d = self.rundir(a)
        m = json.loads((d/'meta.json').read_text())
        other = d.parent/'20200101T000000Z-cccccc'; other.mkdir(mode=0o700)   # 先に始まり、後で失敗した並行実行
        def parallel(**kw):
            (other/'meta.json').write_text(json.dumps({**m, 'id': other.name, 'started': m['started'] - 1, **kw}))
        parallel(exit=2, finished=m['started'] + 1); self.assert_launches(1)
        self.iid.write_text('input-p'); a = self.assert_launches(1); d = self.rundir(a)
        m = json.loads((d/'meta.json').read_text())
        parallel(status='running', exit=None, finished=None); self.assert_launches(1)
        self.git('update-index', '--add', '--cacheinfo', '160000,' + '1' * 40 + ',mod')
        self.assert_launches(1); self.assert_launches(1)

    def test_unknown_runs(self):
        breaks = {
            'item': lambda: (self.lane/'relay_item').write_text(''),
            'lock': lambda: (self.wt/'node_modules/.package-lock.json').rename(self.root/'moved'),
            'fix': lambda: (self.wt/'package.json').write_text('{"scripts":{"lint":"eslint --fix ."}}'),
            'prelint': lambda: (self.wt/'package.json').write_text('{"scripts":{"prelint":"x --fix","lint":"eslint ."}}'),
            'id': lambda: self.iid.write_text('not an id'),
        }
        for name, br in breaks.items():
            with self.subTest(name):
                saved = {p: p.read_text() for p in (self.lane/'relay_item', self.wt/'package.json', self.iid,
                                                    self.wt/'node_modules/.package-lock.json')}
                br(); self.assert_launches(1); self.assert_launches(1)
                for p, text in saved.items(): p.write_text(text)

    def test_recent_failure_and_side_effects_run(self):
        self.assert_launches(1)
        self.mode.write_text('fail')   # mode は入力に含まれないので、強制実行で直近の失敗を作る
        f = self.lint(RELAY_CHECK_LINT_REUSE='0'); self.assertEqual(f.returncode, 2)
        self.mode.write_text('')
        self.assert_launches(1); self.assert_launches(0)   # 失敗より古い成功は使わない
        self.iid.write_text('input-3'); self.mode.write_text('fail')
        for _ in range(2): self.assertEqual(self.assert_launches(1).returncode, 2)
        for mode in ('errorline', 'write'):
            with self.subTest(mode):
                self.mode.write_text(mode); self.iid.write_text('input-' + mode)
                self.assert_launches(1); self.assert_launches(1)

    def test_tampering_runs(self):
        def meta(d, **kw):
            m = json.loads((d/'meta.json').read_text()); m.update(kw); (d/'meta.json').write_text(json.dumps(m))
        def link(d):
            (d/'log').rename(self.root/f'kept-{d.name}'); (d/'log').symlink_to(self.root/f'kept-{d.name}')
        cases = {
            'log': lambda d: (d/'log').write_text('changed'),
            'meta': lambda d: meta(d, started=time.time() + 1),
            'status': lambda d: meta(d, status='running'),
            'broken': lambda d: (d/'meta.json').write_text('{'),
            'mode': lambda d: os.chmod(d/'log', 0o644),
            'link': link,
        }
        for i, (name, br) in enumerate(cases.items()):
            with self.subTest(name):
                self.iid.write_text(f'in-{i}')
                d = self.rundir(self.assert_launches(1)); br(d)
                self.assert_launches(1)
                if name == 'broken': (d/'meta.json').write_text('{}')

    def test_judge_time_is_recorded_and_small(self):
        a = self.assert_launches(1); b = self.assert_launches(0)
        for r in (a, b):
            j = json.loads((self.rundir(r)/'meta.json').read_text())['judge_seconds']
            self.assertTrue(0 < j < 10, j)
        print(f'judge_seconds run={json.loads((self.rundir(a)/"meta.json").read_text())["judge_seconds"]} '
              f'reuse={json.loads((self.rundir(b)/"meta.json").read_text())["judge_seconds"]}')

if __name__ == '__main__':
    unittest.main()
