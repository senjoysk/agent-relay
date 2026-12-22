"""relay-full-test の軽量テスト（偽の ioreg と短いスタブ・一時領域のみ。実際の給電状態は読まない）。"""
import os, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

BIN = str(Path(__file__).resolve().parents[1]/'bin/relay-full-test')
BATTERY = '  |   "ExternalConnected" = No\n  |   "AppleRawExternalConnected" = Yes\n  |   "FedDetails" = ({"FedExternalConnected"=1})\n'
LIMIT = 20

# 引数: 記録先 名前 門 [子孫]。開始を記録し、門のファイルができるまで待って終了を記録する
STUB = r'''
import os, signal, subprocess, sys, time
log, name, gate = sys.argv[1:4]
def note(s): open(log, 'a').write(s + '\n')
if sys.argv[4:] == ['grandchild']:
    for s in (signal.SIGINT, signal.SIGTERM): signal.signal(s, signal.SIG_IGN)
elif sys.argv[4:]:
    g = subprocess.Popen([sys.executable, __file__, log, name + '-g', gate, 'grandchild'])
note('start %s %d' % (name, os.getpid()))
end = time.time() + 60   # LIMIT より長く（自分で終わって成功に見えないように）
while not os.path.exists(gate) and time.time() < end: time.sleep(0.02)
note('end ' + name)
'''

def alive(pid):
    r = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
    return bool(r.stdout.strip()) and not r.stdout.strip().startswith('Z')

class Check(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.log = self.root/'log'; self.gate = self.root/'gate'; self.lock = self.root/'lock'
        self.stub = self.root/'stub.py'; self.stub.write_text(STUB)
        self.power(BATTERY)
        self.procs = []
        self.addCleanup(self.cleanup_procs)   # 後に登録したものが先に走る（一時領域を消す前に止める）

    def cleanup_procs(self):
        self.gate.touch()
        for p in self.procs:
            try: p.communicate(timeout=LIMIT)
            except subprocess.TimeoutExpired: p.kill(); p.communicate()

    def power(self, text, code=0):
        f = self.root/'ioreg'
        (self.root/'ioreg.out').write_text(text)
        f.write_text('#!/bin/sh\ncat "%s"\nexit %d\n' % (self.root/'ioreg.out', code)); f.chmod(0o700)

    def env(self, **extra):
        return {**os.environ, 'PATH': f'{self.root}{os.pathsep}{os.environ["PATH"]}', 'RELAY_FULL_TEST_GRACE': '1', **extra}

    def start(self, *command, lock=None, **env):
        p = subprocess.Popen([sys.executable, BIN, '--lock', str(lock or self.lock), '--', *command],
                             env=self.env(**env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p); return p

    def stub_cmd(self, name, *extra, gate=None):
        return [sys.executable, str(self.stub), str(self.log), name, str(gate or self.gate), *extra]

    def lines(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def events(self):
        return [' '.join(x.split()[:2]) for x in self.lines()]

    def pid(self, name):
        return int(next(x for x in self.lines() if x.startswith(f'start {name} ')).split()[2])

    def until(self, cond):
        end = time.time() + LIMIT
        while not cond():
            self.assertLess(time.time(), end, self.lines()); time.sleep(0.02)

    def waiting(self, p):
        self.assertIn('待ちます', p.stderr.readline())

    def quick(self, *command, **kw):
        p = self.start(*command, **kw)
        out, err = p.communicate(timeout=LIMIT)
        return p.returncode, out, err

    def test_battery_serializes_and_runs_every_time(self):
        a = self.start(*self.stub_cmd('a')); self.until(lambda: 'start a' in self.events())
        b = self.start(*self.stub_cmd('b')); self.waiting(b)
        self.assertNotIn('start b', self.events())
        self.gate.touch()
        for p in (a, b): p.communicate(timeout=LIMIT); self.assertEqual(p.returncode, 0)
        self.assertEqual(self.events(), ['start a', 'end a', 'start b', 'end b'])

    def test_other_lock_path_does_not_wait(self):
        self.start(*self.stub_cmd('a')); self.start(*self.stub_cmd('b'), lock=self.root/'other')
        self.until(lambda: {'start a', 'start b'} <= set(self.events()))

    def test_charging_or_unknown_runs_as_before(self):
        yes = BATTERY.replace('"ExternalConnected" = No', '"ExternalConnected" = Yes')
        for i, (text, code) in enumerate([(yes, 0), ('', 0), (BATTERY, 1), (yes + BATTERY, 0),
                                          ('"FedExternalConnected" = No\n', 0), ('"ExternalConnected" = Maybe\n', 0)]):
            self.power(text, code)
            a, b = f'a{i}', f'b{i}'
            procs = [self.start(*self.stub_cmd(a)), self.start(*self.stub_cmd(b))]
            self.until(lambda: {f'start {a}', f'start {b}'} <= set(self.events()))   # 同時に動く
            self.gate.touch()
            for p in procs: self.assertEqual((p.communicate(timeout=LIMIT)[1], p.returncode), ('', 0))
            self.gate.unlink()
        self.assertFalse(self.lock.exists())

    def test_exit_code_output_and_args(self):
        code = 'import sys; print("out", sys.argv[1:]); print("err", file=sys.stderr); sys.exit(7)'
        for text in (BATTERY, ''):
            self.power(text)
            rc, out, err = self.quick(sys.executable, '-c', code, '--lock', 'a b', '--', '$HOME')
            self.assertEqual((rc, out, err), (7, "out ['--lock', 'a b', '--', '$HOME']\n", 'err\n'))
            self.assertEqual(self.quick(str(self.root/'missing'))[0], 127)
            self.assertEqual(self.quick(str(self.root))[0], 126)
            for sig in (signal.SIGTERM, signal.SIGKILL):
                self.assertEqual(self.quick('/bin/sh', '-c', f'kill -{int(sig)} $$')[0], -sig)
            self.assertEqual(self.quick('/bin/sh', '-c', 'kill -ABRT $$')[0], 134 if text else -signal.SIGABRT)

    def test_usage_and_bad_lock(self):
        for args in ([], ['--lock', 'x', 'true'], ['--lock', '', '--', 'true'], ['--lock', 'x', '--']):
            r = subprocess.run([sys.executable, BIN, *args], env=self.env(), cwd=self.root, capture_output=True, timeout=LIMIT)
            self.assertEqual(r.returncode, 2, args)
        for bad in (self.root, self.root/'no'/'lock'):
            self.assertEqual(self.quick(*self.stub_cmd('x'), lock=bad)[0], 2)
        self.assertEqual(self.lines(), [])

    def test_interrupt_while_waiting_never_launches(self):
        self.start(*self.stub_cmd('a')); self.until(lambda: 'start a' in self.events())
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            b = self.start(*self.stub_cmd('b')); self.waiting(b)
            b.send_signal(sig); b.communicate(timeout=LIMIT)
            self.assertEqual(b.returncode, -sig)
        c = self.start(*self.stub_cmd('c')); self.waiting(c)   # 持ち主のロックは残っている
        self.gate.touch(); c.communicate(timeout=LIMIT)
        self.assertEqual(self.events(), ['start a', 'end a', 'start c', 'end c'])

    def test_stop_while_running_ends_descendants_then_unlocks(self):
        for i, sig in enumerate((signal.SIGTERM, signal.SIGINT)):
            a = self.start(*self.stub_cmd(f'a{i}', 'tree'))
            self.until(lambda: {f'start a{i}', f'start a{i}-g'} <= set(self.events()))
            pids = [self.pid(f'a{i}'), self.pid(f'a{i}-g')]   # 孫は INT/TERM を無視する
            b = self.start('/usr/bin/true'); self.waiting(b)
            a.send_signal(sig)
            self.assertEqual(a.wait(timeout=LIMIT), -sig)   # 出力の EOF は待たない（孫が自分で終わるのを待ってしまう）
            self.assertFalse([p for p in pids if alive(p)])
            b.communicate(timeout=LIMIT); self.assertEqual(b.returncode, 0)

    def cleaning_cmd(self):
        # TERM/INT を受けたら少し後片付けして終わる子
        return [sys.executable, '-c', 'import os,signal,sys,time\n'
                'def h(*_): time.sleep(1.5); open(sys.argv[1], "a").write("cleaned\\n"); os._exit(0)\n'
                'signal.signal(signal.SIGINT, h); signal.signal(signal.SIGTERM, h)\n'
                'open(sys.argv[1], "a").write("ready\\n"); time.sleep(60)', str(self.log)]

    def test_near_duplicate_signal_keeps_grace_later_one_forces(self):
        for gap, expected in ((0.2, ['ready', 'cleaned']), (1.1, ['ready'])):
            self.log.write_text('')
            a = self.start(*self.cleaning_cmd(), RELAY_FULL_TEST_GRACE='15')
            self.until(lambda: self.lines() == ['ready'])
            a.send_signal(signal.SIGINT); time.sleep(gap); a.send_signal(signal.SIGINT)
            self.assertEqual(a.wait(timeout=LIMIT), -signal.SIGINT)
            self.assertEqual(self.lines(), expected)

    def test_stop_still_reaches_child_when_ps_fails(self):
        ps = self.root/'ps'; ps.write_text('#!/bin/sh\nexit 1\n'); ps.chmod(0o700)
        a = self.start(*self.cleaning_cmd(), RELAY_FULL_TEST_GRACE='3')
        self.until(lambda: self.lines() == ['ready'])
        a.send_signal(signal.SIGTERM)
        self.assertEqual(a.wait(timeout=LIMIT), -signal.SIGTERM)
        self.assertEqual(self.lines(), ['ready', 'cleaned'])

    def test_killed_wrapper_or_leftover_process_does_not_keep_lock(self):
        a = self.start(*self.stub_cmd('a')); self.until(lambda: 'start a' in self.events())
        a.kill(); a.wait(timeout=LIMIT)
        rc, _, err = self.quick('/usr/bin/true')
        self.assertEqual((rc, err), (0, ''))
        # コマンドが裏に残したプロセスは止めず、ロックも握らせない
        cmd = ' '.join(f"'{x}'" for x in self.stub_cmd('bg'))
        self.assertEqual(self.quick('/bin/sh', '-c', f'{cmd} >/dev/null 2>&1 &')[0], 0)
        self.until(lambda: 'start bg' in self.events())
        rc, _, err = self.quick('/usr/bin/true')
        self.assertEqual((rc, err), (0, ''))
        self.assertTrue(alive(self.pid('bg')))
        self.gate.touch(); self.until(lambda: {'end a', 'end bg'} <= set(self.events()))

if __name__ == '__main__':
    unittest.main()
