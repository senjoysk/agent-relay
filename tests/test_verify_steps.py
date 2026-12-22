import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'templates'))
from verify_steps import run_steps, verify

STUB = """
import json,os,sys
from pathlib import Path
stage, mode=sys.argv[1:]
print(stage)
with open('calls','a') as f:
    print(stage,file=f)
if stage == mode:
    sys.exit(1)
if stage == 'build':
    Path('binary').write_text('ok')
elif stage == 'focus' and mode in ('binary','config','src'):
    Path(mode).write_text('changed')
elif mode != 'missing':
    Path(os.environ['RELAY_REPORT']).write_text(json.dumps(dict(
        passed=int(mode!='zero'),failed=int(mode=='failed'),complete=mode!='incomplete')))
"""

class Steps(unittest.TestCase):
    def execute(self, mode):
        args = {s:[sys.executable,'-c',STUB,s,mode] for s in ('build','focus','full')}
        return verify(args, lambda:['src','config'], lambda:['binary'], self.logs)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir,Path.cwd())
        self.logs=Path(temp.name)
        for w in ['a','b']:
            folder=self.logs/w
            folder.mkdir()
            for name in ('src','config'):
                (folder/name).write_text('same')
        os.chdir(self.logs/'a')

    def test_stops(self):
        for mode in ('build','focus','full','zero','missing','incomplete','failed','binary','config','src'):
            with self.subTest(mode=mode):
                Path('calls').write_text('')
                with self.assertRaises((subprocess.CalledProcessError,ValueError,FileNotFoundError)):
                    self.execute(mode)
                expected=['build','focus','full'][:{'build':1,'full':3}.get(mode,2)]
                self.assertEqual(Path('calls').read_text().splitlines(),expected)

    def test_no_replay_or_cross_tree_reuse(self):
        for name in ['a','b']:
            os.chdir(self.logs/name)
            run=self.execute('ok')
            for _ in range(2):
                self.assertEqual((run/'full.log').read_text(),'full\n')
            self.assertEqual(Path('calls').read_text().splitlines(),['build','focus','full'])


# Q1562 相当：DB（副作用・毎回）→ backend → build → front。front は marker が無い初回だけ落ちる。
STEP = """
import sys,os
from pathlib import Path
name=sys.argv[1]
log=Path(os.environ['CALLS'])
with log.open('a') as f: print(name,file=f)
assert not any(k.startswith('RELAY_VERIFY_') for k in os.environ)
if name == 'build': Path('dist').write_text(Path('front.src').read_text())
fail=Path(os.environ['CALLS']).with_name('fail-'+name)
if fail.exists(): sys.exit(int(fail.read_text()))
"""


class Reuse(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        self.base = Path(temp.name).resolve()
        self.tree = self.base/'tree'
        self.tree.mkdir()
        os.chdir(self.tree)
        for name in ('back.src', 'front.src'):
            Path(name).write_text('1')
        Path('.gitignore').write_text('dist\n')
        for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'base']):
            subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid', *args], check=True)
        self.calls = self.base/'calls'
        self.session = self.new_session('v1')
        self.settings = {'tool': '1'}
        self.extra = {}

    def new_session(self, name):
        (self.base/name).mkdir()
        return self.base/name

    def steps(self):
        def step(name, **kw):
            return dict(name=name, argv=[sys.executable, '-c', STEP, name], **kw)
        return [step('db'),
                step('backend', reuse=True, inputs=lambda: ['back.src'], settings=self.settings),
                step('build', reuse=True, inputs=lambda: ['front.src'], outputs=lambda: ['dist']),
                step('front', reuse=True, deps=['build'], inputs=lambda: ['front.src'])]

    def run_once(self, attempt, session=None, steps=None):
        """1回流して (終了値, 起動した工程) を返す。"""
        session = session or self.session
        env = {'CALLS': str(self.calls), 'RELAY_VERIFY_ID': session.name,
               'RELAY_VERIFY_ATTEMPT': str(attempt), 'RELAY_VERIFY_DIR': str(session), **self.extra}
        self.calls.write_text('')
        with mock.patch.dict(os.environ, env):
            code = run_steps(steps or self.steps())
        return code, self.calls.read_text().split()

    def fail(self, name, code=1):
        (self.base/('fail-'+name)).write_text(str(code))

    def recover(self, name='front'):
        (self.base/('fail-'+name)).write_text('0')

    def first_then_recover(self):
        self.fail('front', 75)
        self.assertEqual(self.run_once(1), (75, ['db', 'backend', 'build', 'front']))
        self.recover()

    def history(self, attempt):
        rows = (self.session/f'steps-{attempt}.jsonl').read_text().splitlines()
        return {r['step']: r for r in map(json.loads, rows)}

    def test_retry_reuses_only_pure_successes(self):
        self.first_then_recover()
        self.assertEqual(self.run_once(2), (0, ['db', 'front']))
        rows = self.history(2)
        self.assertEqual([rows[n]['action'] for n in ('db', 'backend', 'build', 'front')],
                         ['run', 'reused', 'reused', 'run'])
        self.assertEqual(rows['front']['reason'], 'no-record')
        self.assertLess(sum(r['judge_seconds'] for r in rows.values()), 2)
        print('judge_seconds', round(sum(r['judge_seconds'] for r in rows.values()), 3))

    def test_changes_rerun_step_and_downstream(self):
        def revision():
            subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid',
                            'commit', '-qm', 'x', '--allow-empty'], check=True)
        cases = {
            'input': (lambda: Path('front.src').write_text('2'), ['db', 'backend', 'build', 'front']),
            'back': (lambda: Path('back.src').write_text('2'), ['db', 'backend', 'build', 'front']),
            'artifact': (lambda: Path('dist').write_text('x'), ['db', 'build', 'front']),
            'missing-input': (lambda: Path('back.src').rename('gone'), ['db', 'backend', 'build', 'front']),
            'settings': (lambda: self.settings.update(tool='2'), ['db', 'backend', 'front']),
            'env': (lambda: self.extra.update(OTHER='2'), ['db', 'backend', 'build', 'front']),
            'revision': (revision, ['db', 'backend', 'build', 'front']),
        }
        for number, (label, (change, expected)) in enumerate(cases.items()):
            with self.subTest(label):
                self.session = self.new_session(f'c{number}')
                self.settings, self.extra = {'tool': '1'}, {}
                Path('back.src').write_text('1')
                Path('front.src').write_text('1')
                self.first_then_recover()
                change()
                self.assertEqual(self.run_once(2), (0, expected))

    def test_new_verification_and_manual_run_execute_everything(self):
        everything = (0, ['db', 'backend', 'build', 'front'])
        self.assertEqual(self.run_once(1), everything)
        self.assertEqual(self.run_once(1), everything)  # 同じ記録先でも最初の試行は使い回さない
        self.assertEqual(self.run_once(2, self.new_session('v2')), everything)
        self.calls.write_text('')
        with mock.patch.dict(os.environ, {'CALLS': str(self.calls)}):
            for key in ('RELAY_VERIFY_ID', 'RELAY_VERIFY_ATTEMPT', 'RELAY_VERIFY_DIR'):
                os.environ.pop(key, None)  # このテスト自体を VERIFY_CMD で流しても「手で流す」にする
            self.assertEqual(run_steps(self.steps()), 0)
        self.assertEqual(self.calls.read_text().split(), everything[1])
        # 別の ID の記録は使わない
        other = self.new_session('v3')
        (self.session/'steps').rename(other/'steps')
        self.assertEqual(self.run_once(2, other), everything)

    def test_failed_dependency_not_started(self):
        self.fail('build', 3)
        self.assertEqual(self.run_once(1), (3, ['db', 'backend', 'build']))
        self.assertEqual(self.history(1)['front']['action'], 'not-started')
        self.assertEqual(self.run_once(2), (3, ['db', 'build']))

    def test_rerun_dependency_forces_downstream_and_failed_rerun_drops_record(self):
        steps = self.steps()
        steps[1]['deps'] = ['db']
        self.fail('front')
        self.run_once(1, steps=steps)
        self.recover()
        self.assertEqual(self.run_once(2, steps=steps), (0, ['db', 'backend', 'front']))
        self.assertEqual(self.history(2)['backend']['reason'], 'dependency-ran')

    def test_failed_rerun_drops_old_success(self):
        self.assertEqual(self.run_once(1)[0], 0)
        Path('back.src').write_text('2')
        self.fail('backend')
        self.assertEqual(self.run_once(2), (1, ['db', 'backend']))
        self.recover('backend')
        Path('back.src').write_text('1')  # 成功したときと同じ条件に戻す
        self.assertEqual(self.run_once(3)[1], ['db', 'backend'])

    def test_each_condition_alone_prevents_reuse(self):
        """git の差分に出ない変化・成果物・引数を単独で変え、理由まで確かめる。"""
        outside, made = self.base/'outside', self.base/'made'
        for name in ('v1', 'v2'):
            (self.base/name.replace('v', 'target')).write_text('same')
        link = self.base/'link'
        arg = ['a']
        def steps():
            a, b, c = self.steps()[1:]
            a['inputs'] = lambda: [outside, link, self.base/'target1', self.base/'target2']
            a['argv'] = a['argv'] + arg
            b['outputs'] = lambda: ['dist', made]
            return [a, b, c]
        def relink():
            link.rename(self.base/'old-link')
            link.symlink_to(self.base/'target2')
        cases = {
            'inputs': (lambda: outside.write_text('2'), 'backend', 'changed:inputs'),
            'symlink': (relink, 'backend', 'changed:inputs'),
            'command': (lambda: arg.append('b'), 'backend', 'changed:command'),
            'outputs': (lambda: made.write_text('2'), 'build', 'changed:outputs'),
            'dependencies': (lambda: made.write_text('3'), 'front', 'dependency-ran'),
        }
        for number, (label, (change, name, reason)) in enumerate(cases.items()):
            with self.subTest(label):
                self.session = self.new_session(f'd{number}')
                outside.write_text('1')
                made.write_text('1')
                link.symlink_to(self.base/'target1')
                self.assertEqual(self.run_once(1, steps=steps())[0], 0)
                change()
                self.assertEqual(self.run_once(2, steps=steps())[0], 0)
                self.assertEqual(self.history(2)[name]['reason'], reason)
                link.rename(self.base/f'used-link{number}')
                del arg[1:]
        # 依存先の成果物の条件だけ：build の記録はそのまま、front の記録だけが古い状態を作る
        self.session = self.new_session('dep')
        link.symlink_to(self.base/'target1')
        self.run_once(1, steps=steps())
        made.write_text('4')
        only_build = steps()[:2]
        self.run_once(1, steps=only_build)
        self.run_once(2, steps=steps())
        self.assertEqual(self.history(2)['build']['action'], 'reused')
        self.assertEqual(self.history(2)['front']['reason'], 'changed:dependencies')

    def test_downstream_not_started_after_dependency_rerun_is_not_reused_later(self):
        def steps():
            _, backend, _, front = self.steps()
            front['deps'] = ['backend']
            middle = dict(name='middle', argv=[sys.executable, '-c', STEP, 'middle'])
            return [backend, middle, front]
        self.run_once(1, steps=steps())
        self.settings['tool'] = '2'  # backend の条件だけ変わる
        self.fail('middle')
        self.assertEqual(self.run_once(2, steps=steps())[1], ['backend', 'middle'])
        self.recover('middle')
        self.assertEqual(self.run_once(3, steps=steps())[1], ['middle', 'front'])

    def test_confirmed_report_is_accepted_and_reused(self):
        steps = self.steps()
        steps[1].update(report=True, argv=[sys.executable, '-c',
            "import os,json; json.dump(dict(passed=1,failed=0,complete=True), open(os.environ['RELAY_REPORT'],'w'))"])
        self.assertEqual(self.run_once(1, steps=steps)[0], 0)
        self.run_once(2, steps=steps)
        self.assertEqual(self.history(2)['backend']['action'], 'reused')

    def test_input_changed_during_run_is_not_reused(self):
        steps = self.steps()
        steps[1]['argv'] = [sys.executable, '-c', "open('back.src','a').write('+')"]
        self.run_once(1, steps=steps)
        self.run_once(2, steps=steps)
        self.assertEqual(self.history(2)['backend']['reason'], 'no-record')

    def test_report_required_when_declared(self):
        steps = self.steps()
        steps[1]['report'] = True
        self.assertEqual(self.run_once(1, steps=steps), (1, ['db', 'backend']))

    def test_invalid_declaration_starts_nothing(self):
        steps = self.steps()
        steps[0]['deps'] = ['front']
        self.calls.write_text('')
        with self.assertRaises(ValueError):
            run_steps(steps)
        self.assertEqual(self.calls.read_text(), '')

if __name__ == "__main__":
    unittest.main()
