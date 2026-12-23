"""実際の取り込み関数を一時リポジトリで動かす。外部サービスは使わない。"""
import os, subprocess as sp, tempfile, unittest, unittest.mock
from pathlib import Path
import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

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
        self.bin=Path(__file__).resolve().parents[1]/'bin'
        s=(self.bin/'agent-relay').read_text()
        part=lambda a,b: s[s.index(a):s.index(b,s.index(a))+len(b)]
        self.script = """set -u
zmodload zsh/system
NAME=trial DIR=$PWD REPO=$PWD LANE_ROOT=$PWD/wt STOPFLAG=$PWD/stop
other_lane_has_fix_priority() { return 1; }
WATCH='""" + str(self.bin/'relay-watch') + """' WATCH_ID=''
""" + part('watch_new_id() {','\n}\n') + part('watch_start_stop_only() {','\n}\n') + part('watch_end() {','\n}\n') + s[s.index('CUT_OK=0 CUT_PENDING=0'):s.index('\n}\n',s.index('lane_wait_child() {'))+3] + s[s.index('verify_attempt() {'):s.index('\n}\n',s.index('merge_lane_once() {'))+3] + '\nmerge_lane_once 1\n'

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

class VerifyAlways(Verify):
    """VERIFY_ALWAYS=1：rebase しなくても取り込みの前に1回流す。親のテストも、この設定のまま同じ結果になることを確かめる。"""
    COUNT = 'echo run >> "$DIR/count"'

    def setUp(self):
        super().setUp()
        p = unittest.mock.patch.dict(os.environ, {'VERIFY_ALWAYS': '1'})
        p.start()
        self.addCleanup(p.stop)

    def no_marker(self):
        (self.lane/'need_verify').rename(self.lane/'need_verify.off')

    def test_runs_once_without_rebase(self):
        self.no_marker()
        self.assertEqual(self.run_check(self.COUNT), 0)
        self.assertEqual(self.count_runs(), 1)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'candidate')

    def test_off_does_not_run_without_rebase(self):
        self.no_marker()
        for value in ('', '0'):
            os.environ['VERIFY_ALWAYS'] = value
            self.git('-C', 'wt/1', 'commit', '--allow-empty', '-qm', 'off' + value)
            self.assertEqual(self.run_check(self.COUNT), 0)
            self.assertEqual(self.git('log', '-1', '--format=%s'), 'off' + value)
        self.assertEqual(self.count_runs(), 0)

    def test_failure_blocks_merge(self):
        self.no_marker()
        self.assertEqual(self.run_check(self.COUNT + '; exit 1', 'transient'), 11)
        self.assertEqual(self.count_runs(), 1)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'base')
        self.assertTrue((self.lane/'need_verify').exists())
        self.assertEqual((self.lane/'merge_fail_reason').read_text(), 'verify\n')

    def test_unrecorded_blocks_merge(self):
        self.no_marker()
        (self.lane/'item').rename(self.lane/'item.off')
        self.assertEqual(self.run_check(self.COUNT), 11)
        self.assertEqual(self.count_runs(), 0)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'base')

    def test_rebase_runs_once(self):
        self.no_marker()
        self.git('commit', '--allow-empty', '-qm', 'moved')
        self.assertEqual(self.run_check(self.COUNT), 0)
        self.assertEqual(self.count_runs(), 1)
        self.assertEqual(self.git('log', '-2', '--format=%s').split(), ['candidate', 'moved'])

    def test_no_commits_does_not_run(self):
        self.no_marker()
        self.git('merge', '-q', '--ff-only', 'relay/lane1')
        self.assertEqual(self.run_check(self.COUNT), 0)
        self.assertEqual(self.count_runs(), 0)

    def test_branch_differs_from_verified_commit(self):
        """検証した HEAD と取り込むブランチの先が違えば、検証が通っても取り込まない。"""
        self.no_marker()
        self.git('-C', 'wt/1', 'checkout', '-q', '--detach', 'main')
        self.assertEqual(self.run_check(self.COUNT), 11)
        self.assertEqual(self.git('log', '-1', '--format=%s', 'main'), 'base')
        self.git('-C', 'wt/1', 'checkout', '-q', 'relay/lane1')
        commit = 'git -c user.name=T -c user.email=t@example.invalid commit --allow-empty -qm sneaked'
        self.assertEqual(self.run_check(commit), 11)
        self.assertEqual(self.git('log', '-1', '--format=%s', 'main'), 'base')
        self.assertIn('取り込まない', (self.lane/'merge_fail_tail').read_text())

    def test_waiting_for_repo_does_not_rerun(self):
        """検証のあと REPO の直しかけで取り込めないとき、待ちのやり直しでは流し直さず、main が動けば流す。"""
        self.no_marker()
        (self.root/'wt/1/a.txt').write_text('lane\n')
        self.git('-C', 'wt/1', 'add', 'a.txt')
        self.git('-C', 'wt/1', 'commit', '-qm', 'file')
        (self.root/'a.txt').write_text('dirty\n')
        # 待ちの sleep を差し替え、3回目に main を進め、5回目に直しかけをどかす
        hook = """MERGE_RETRY_SEC=1 NAME=trial
notify() { :; }
sleep() { echo w >> $DIR/waits; case $(wc -l < $DIR/waits | tr -d ' ') in
  3) cp $DIR/count $DIR/count3; git -c user.name=T -c user.email=t@example.invalid commit --allow-empty -qm moved ;;
  5) mv $DIR/a.txt $DIR/a.off ;; esac }
"""
        self.script = hook + self.script
        with unittest.mock.patch.dict(os.environ, {'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}):
            self.assertEqual(self.run_check(self.COUNT), 0)
        self.assertEqual((self.root/'count3').read_text().split(), ['run'])
        self.assertEqual(self.count_runs(), 2)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'file')
        self.assertEqual(len((self.root/'merge-wait.tsv').read_text().splitlines()), 2)

    def test_wait_for_other_lane_is_recorded(self):
        lock = self.root/'merge.lock'
        lock.touch()
        holder = sp.Popen(['zsh', '-f', '-c', 'zmodload zsh/system; zsystem flock -f fd "$1"; echo held; sleep 1.5', 'x', str(lock)],
                          stdout=sp.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.assertEqual(holder.stdout.readline(), 'held\n')
        self.assertEqual(self.run_check(self.COUNT), 0)
        head, row = (self.root/'merge-wait.tsv').read_text().splitlines()
        self.assertEqual(head.split('\t'), ['日時', '項目', 'レーン', '待ち秒'])
        self.assertEqual(row.split('\t')[1:3], ['Q01', '1'])
        self.assertGreaterEqual(float(row.split('\t')[3]), 1.0)


class VerifyAlwaysConfig(unittest.TestCase):
    def run_relay(self, config, *args):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)/'proj'
            proj.mkdir()
            (Path(td)/'repo').mkdir()
            (proj/'config').write_text(f'REPO="{td}/repo"\n' + config)
            env = {k: v for k, v in os.environ.items() if not k.startswith(('AGENT_RELAY_', 'RELAY_'))}
            return sp.run([str(Path(__file__).resolve().parents[1]/'bin/agent-relay'), 'proj', *args],
                          env=dict(env, AGENT_RELAY_HOME=td, CLAUDE_BIN='/usr/bin/false'),
                          capture_output=True, text=True, timeout=20)

    def test_empty_cmd_refuses_to_start(self):
        for cmd in ('', 'VERIFY_CMD="  "\n'):
            for args in (['1'], ['start', '--count', '1']):
                r = self.run_relay('VERIFY_ALWAYS=1\n' + cmd, *args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn('VERIFY_CMD が空', r.stderr)

    def test_bad_value_refuses_to_start(self):
        r = self.run_relay('VERIFY_ALWAYS=yes\nVERIFY_CMD=true\n', '1')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('VERIFY_ALWAYS は', r.stderr)

    def test_status_and_stop_still_work(self):
        for cmd in ('status', 'stop'):
            bad, good = (self.run_relay(c, cmd) for c in ('VERIFY_ALWAYS=1\n', ''))
            self.assertEqual(bad.returncode, good.returncode, bad.stderr)
            self.assertNotEqual(bad.returncode, 2, bad.stderr)
            self.assertNotIn('VERIFY_ALWAYS', bad.stderr)


if __name__ == "__main__":
    unittest.main()
