"""実際の取り込み関数を一時リポジトリで動かす。外部サービスは使わない。"""
import os, subprocess as sp, tempfile, unittest
from pathlib import Path

class Verify(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.lane = self.root/'lanes/1'
        self.lane.mkdir(parents=True)
        (self.root/'log').mkdir()
        (self.lane/'need_verify').touch()
        (self.lane/'item').write_text('Q01\n')
        self.git('init','-q','-b','main','.')
        self.git('commit','--allow-empty','-qm','base')
        self.git('worktree','add','-qb','relay/lane1','wt/1')
        self.git('-C','wt/1','commit','--allow-empty','-qm','candidate')
        s=(Path(__file__).resolve().parents[1]/'bin/agent-relay').read_text()
        self.script = """set -u
zmodload zsh/system
NAME=trial DIR=$PWD REPO=$PWD LANE_ROOT=$PWD/wt STOPFLAG=$PWD/stop
other_lane_has_fix_priority() { return 1; }
""" + s[s.index('verify_attempt() {') if 'verify_attempt() {' in s else s.index('merge_lane_once() {'):s.index('\n}\n',s.index('merge_lane_once() {'))+3] + '\nmerge_lane_once 1\n'

    def git(self,*args):
        return sp.check_output(['git','-c','user.name=Test','-c','user.email=test@example.invalid',*args],cwd=self.root,text=True).strip()

    def run_check(self,cmd,policy='legacy',timeout=6):
        return sp.run(['zsh','-f','-c',self.script],cwd=self.root,timeout=timeout,
                      env=dict(os.environ,VERIFY_CMD=cmd,VERIFY_RETRY=policy)).returncode

    def test_first_failure(self):
        self.assertEqual(self.run_check('if [[ -e $DIR/once ]]; then echo ok; else touch "$DIR/once"; echo first; exit 1; fi'),0)
        folder,=(self.root/'log').iterdir()
        self.assertEqual((folder/'1.log').read_text(),'first\n')
        self.assertEqual((folder/'2.log').read_text(),'ok\n')
        self.assertEqual((self.lane/'verify.out').read_text(),'ok\n')
        self.assertIn('exit=1',(folder/'1.meta').read_text())
        self.assertIn('revision='+self.git('rev-parse','main'),(folder/'2.meta').read_text())

    def test_marker_during_run_then_emptied(self):
        target = self.root/'unrelated'
        target.write_text('keep')
        (self.lane/'verify_active').symlink_to(target)
        (self.lane/'verify_active.tmp').symlink_to(target)
        cmd = 'cp "$DIR/lanes/1/verify_active" "$DIR/seen"; exit 1'
        self.assertEqual(self.run_check(cmd,'transient'),11)
        self.assertEqual(target.read_text(), 'keep')
        seen = (self.root/'seen').read_text()
        folder,=(self.root/'log').iterdir()
        self.assertEqual(seen,f'item=Q01\nlane=1\nattempt=1\nlog={folder}/1.log\n')
        self.assertEqual((self.lane/'verify_active').read_text(),'')

    def test_separate(self):
        for item in ['Q01','Q02']:
            (self.lane/'item').write_text(item+'\n')
            self.assertEqual(self.run_check('echo "$task-$attempt"; exit 1'),11)
            self.assertEqual((self.lane/'merge_fail_tail').read_text(),item+'-2\n')
            self.assertEqual(self.git('log','-1','--format=%s'),'base')
        self.assertEqual(sorted(f.read_text().strip() for f in (self.root/'log').glob('*/1.log')),['Q01-1','Q02-1'])

    def test_transient_policy(self):
        for code in (1,2,125,75):
            cmd = 'echo run >> "$DIR/count"; exit '+str(code)
            before = len(list((self.root/'log').glob('*/*.log')))
            self.assertEqual(self.run_check(cmd,'transient'),11)
            self.assertEqual(self.git('log','-1','--format=%s'),'base')
            self.assertEqual(len(list((self.root/'log').glob('*/*.log')))-before,2 if code==75 else 1)
        self.assertEqual((self.root/'count').read_text().splitlines(),['run']*5)
        self.git('-C','wt/1','commit','--allow-empty','-qm','fixed')
        self.assertEqual(self.run_check('echo checked','transient'),0)
        self.assertEqual(self.git('log','-1','--format=%s'),'fixed')
        self.assertEqual((self.lane/'verify.out').read_text(),'checked\n')

    def test_transient_recovers(self):
        self.assertEqual(self.run_check('if [[ $attempt == 1 ]]; then exit 75; fi; echo ok','transient'),0)
        self.assertEqual((self.lane/'verify.out').read_text(),'ok\n')
        self.assertEqual(len(list((self.root/'log').glob('*/*.log'))),2)

    def count_runs(self):
        path = self.root/'count'
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_same_compile_failure_runs_fewer_times(self):
        """同じ模擬コンパイル失敗：未設定相当(legacy)は2回、transient は1回。どちらも取り込まない。"""
        cmd = 'echo run >> "$DIR/count"; echo "compile error" >&2; exit 1'
        runs = {}
        for policy in ('legacy', 'transient'):
            before = self.count_runs()
            self.assertEqual(self.run_check(cmd, policy), 11)
            runs[policy] = self.count_runs() - before
            self.assertEqual(self.git('log', '-1', '--format=%s'), 'base')
            self.assertIn('compile error', (self.lane/'merge_fail_tail').read_text())
        self.assertEqual(runs, {'legacy': 2, 'transient': 1})

    def test_transient_max_two_runs(self):
        self.assertEqual(self.run_check('echo run >> "$DIR/count"; exit 75', 'transient'), 11)
        self.assertEqual(self.count_runs(), 2)

    def test_no_stale_verify_out_when_not_recorded(self):
        """記録前に失敗したとき、過去の verify.out を今回の失敗として渡さず、検証も流さない。"""
        (self.lane/'verify.out').write_text('OLD FAILURE\n')
        (self.lane/'item').rename(self.lane/'item.off')
        for policy in ('legacy', 'transient'):
            self.assertEqual(self.run_check('echo run >> "$DIR/count"', policy), 11)
            self.assertFalse((self.lane/'verify.out').exists())
            self.assertNotIn('OLD', (self.lane/'merge_fail_tail').read_text())
            self.assertEqual(self.count_runs(), 0)
            self.assertEqual(self.git('log', '-1', '--format=%s'), 'base')

    def test_log_copy_failure_does_not_rerun(self):
        """検証後の verify.out 保存に失敗しても、成功扱い・流し直しをしない。"""
        cmd = 'echo run >> "$DIR/count"; ln -s /nonexistent/x "$DIR/lanes/1/verify.out"'
        for policy in ('legacy', 'transient'):
            before = self.count_runs()
            self.assertEqual(self.run_check(cmd, policy), 11)
            self.assertEqual(self.count_runs() - before, 1)
            self.assertEqual(self.git('log', '-1', '--format=%s'), 'base')

    def test_previous_output_is_moved_not_deleted(self):
        (self.lane/'verify.out').write_text('OLD\n')
        self.assertEqual(self.run_check('echo new'), 0)
        self.assertEqual((self.lane/'verify.out').read_text(), 'new\n')
        folder,=(self.root/'log').iterdir()
        self.assertEqual((folder/'1.prev').read_text(), 'OLD\n')
        self.assertEqual(oct(folder.stat().st_mode & 0o777), '0o700')

    def test_input_id_recorded_only_when_valid(self):
        def meta(env):
            import shutil
            for d in (self.root/'log').iterdir(): shutil.move(str(d), str(self.root/('old-'+d.name)))
            (self.lane/'need_verify').touch()
            self.git('-C','wt/1','commit','--allow-empty','-qm','again')
            sp.run(['zsh','-f','-c',self.script],cwd=self.root,timeout=6,env=dict(os.environ,VERIFY_CMD='true',VERIFY_RETRY='legacy',**env))
            folder,=(self.root/'log').iterdir()
            return (folder/'1.meta').read_text()
        self.assertIn('input_id=abc-1.2\n',meta({'VERIFY_INPUT_ID_CMD':'echo abc-1.2'}))
        self.assertIn('input_id=\n',meta({'VERIFY_INPUT_ID_CMD':'echo "bad value"'}))
        self.assertIn('input_id=\n',meta({'VERIFY_INPUT_ID_CMD':'exit 3'}))
        self.assertIn('input_id=\n',meta({}))

    def test_verify_cmd_receives_common_id_and_attempt(self):
        cmd = 'echo "$RELAY_VERIFY_ID $RELAY_VERIFY_ATTEMPT $RELAY_VERIFY_DIR" >> "$DIR/seen"; exit 1'
        for _ in range(2):
            self.assertEqual(self.run_check(cmd), 11)
        rows = [line.split(' ', 2) for line in (self.root/'seen').read_text().splitlines()]
        self.assertEqual([r[1] for r in rows], ['1', '2', '1', '2'])
        self.assertEqual(rows[0][0], rows[1][0])
        self.assertNotEqual(rows[0][0], rows[2][0])
        for verify_id, _, folder in rows:
            self.assertEqual(Path(folder), self.root/'log'/verify_id)

    def test_step_reuse_through_merge(self):
        """Q1562 相当を実際の取り込み関数で流す：DB は毎回、成功済みの backend は流し直さない。"""
        script = self.root/'verify.py'
        script.write_text(f"""
import os, sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1]/'templates')!r})
from verify_steps import run_steps
def step(name, code, **kw):
    body = "import sys; open(sys.argv[1],'a').write(sys.argv[2]+chr(10)); " + code
    return dict(name=name, argv=[sys.executable, '-c', body, {str(self.root/'count')!r}, name], **kw)
once = {str(self.root/'once')!r}
sys.exit(run_steps([
    step('db', 'pass'),
    step('backend', 'pass', reuse=True, inputs=lambda: [__file__]),
    step('front', f"import os; p={{once!r}}; ok=os.path.exists(p); open(p,'w').close(); sys.exit(0 if ok else 75)",
         reuse=True, inputs=lambda: [__file__]),
]))
""")
        self.assertEqual(self.run_check('python3 "$DIR/verify.py"', 'transient'), 0)
        self.assertEqual((self.root/'count').read_text().split(), ['db', 'backend', 'front', 'db', 'front'])
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'candidate')

if __name__ == "__main__":
    unittest.main()
