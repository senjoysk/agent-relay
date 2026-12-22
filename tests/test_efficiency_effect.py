"""処理効率の効果検証（Q75）。計測メタ・集計・工程の再利用・lint の再利用を同じ匿名の合成fixtureで通し、従来と比べる。
偽 npm と小さな Python 工程、一時領域だけ。実 npm・DB・外部サービス・claude は使わない。
採否基準: 結果（終了値・表示・取り込み）が従来と一致し、起動数が減り、DB 相当・失敗・入力不明は必ず起動すること。
時間は合成の待ち（1起動 DELAY 秒）での実測を表示するだけで、合否には使わない。"""
import json, re, sys, time, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
import test_relay_check_reuse as lint_fixture     # モジュールとして読む（既存テストは流し直さない）
import test_verify_attempts as verify_fixture

DELAY = 0.3
NPM = '''#!%s
import sys,time
open(%%r,"a").write("x")
time.sleep(%%r)
src=open("src.js").read().strip()
print("src.js\\n  1:1  warning  unused "+src+"  no-unused-vars")
if src=="BAD": print("  2:2  error  bad  no-undef")
sys.exit(1 if src=="BAD" else 0)
''' % sys.executable
# (ソースの内容, 入力IDが分かるか)。同じ入力の反復・入力変更・失敗の反復・入力不明。
# 入力不明は同じ内容の成功の直後に置く（不明なのに古い成功を使えば起動数で分かる）
SEQUENCE = [('v1', True)]*3 + [('v2', True)]*2 + [('BAD', True)]*2 + [('v1', True)] + [('v1', False)]*2
ID_RE = re.compile(r'\d{8}T\d{6}Z-[0-9a-f]{6}')

def normalize(text):
    text = re.sub(r' reused=\S+', '', ID_RE.sub('ID', text))
    return re.sub(r'\d+\.\d+s', 'Ns', text)

def efficiency(log):
    lint_fixture.subprocess.run([sys.executable, str(ROOT/'bin/relay-efficiency'), 'update', str(log)],
                                check=True, capture_output=True)
    return json.loads((log/'efficiency/summary.json').read_text())

class Effect(unittest.TestCase):
    def lint_mode(self, env):
        f = lint_fixture.Reuse(); f.setUp(); self.addCleanup(f.doCleanups)
        (f.bin/'npm').write_text(NPM % (str(f.runs), DELAY))
        (f.wt/'src.js').write_text('v0'); f.git('add', 'src.js'); f.git('commit', '-q', '-m', 's')
        calls, unknown = f.root/'id-calls', f.root/'unknown'
        idcmd = f'echo x >> {calls}; test ! -e {unknown} && git hash-object src.js'
        env = {k: (idcmd if k == 'RELAY_CHECK_INPUT_ID_CMD' and v else v) for k, v in env.items()}
        results, wall, judge, starts = [], 0.0, 0.0, []
        for src, known in SEQUENCE:
            (f.wt/'src.js').write_text(src)
            if not known: unknown.touch()
            before, t = f.count(), time.monotonic()
            r = f.lint(**env)
            wall += time.monotonic() - t
            starts.append(f.count() - before)
            show = f.rc('show')
            results.append((r.returncode, normalize(r.stdout), normalize(show.stdout.split('\n', 1)[1])))
            judge += json.loads((f.rundir(r)/'meta.json').read_text())['judge_seconds']
        self.assertEqual(f.rc('archive', 'Q74', str(f.root/'log/relay-check-history')).returncode, 0)
        return dict(results=results, starts=starts, wall=wall, judge=judge,
                    id_calls=len(calls.read_text().split()) if calls.exists() else 0,
                    hist=efficiency(f.root/'log')['hist']['Q74'])

    def test_lint(self):
        off = dict(RELAY_CHECK_LINT_REUSE=None, RELAY_CHECK_INPUT_ID_CMD=None)
        old = self.lint_mode(off)
        measure = self.lint_mode(dict(off, RELAY_CHECK_INPUT_ID_CMD=True))
        new = self.lint_mode(dict(RELAY_CHECK_LINT_REUSE='1', RELAY_CHECK_INPUT_ID_CMD=True))
        self.assertEqual(old['results'], measure['results'])
        self.assertEqual(old['results'], new['results'])
        self.assertEqual([c for c, _, _ in old['results']], [0]*5 + [1]*2 + [0]*3)
        self.assertEqual(old['starts'], [1]*10)
        self.assertEqual(measure['starts'], [1]*10)
        self.assertEqual(new['starts'], [1, 0, 0, 1, 0, 1, 1, 1, 1, 1])
        self.assertEqual((old['id_calls'], old['judge']), (0, 0))
        def hist(m): return tuple(m['hist'][k] for k in ('runs', 'reused', 'judged', 'unjudged', 'repeat_runs'))
        self.assertEqual(hist(old), (10, 0, 0, 10, 0))       # 入力IDなしは判定不能（0件と区別）
        self.assertEqual(hist(measure), (10, 0, 8, 2, 5))  # 反復の検出：v1で3・v2で1・失敗で1
        self.assertEqual(hist(new), (7, 3, 5, 2, 2))       # 残る反復は失敗の流し直しと、失敗後の v1 の実行
        for name, m in (('従来', old), ('計測のみ', measure), ('再利用', new)):
            print(f"lint {name}: starts={sum(m['starts'])} wall={m['wall']:.2f}s judge={m['judge']:.2f}s id_calls={m['id_calls']}")

    def verify_mode(self, reuse):
        """Q1562 相当：DB 相当は毎回、backend は成功、front は1回目だけ失敗して流し直し。"""
        f = verify_fixture.Verify(); f.setUp(); self.addCleanup(f.doCleanups)
        script = f.root/'verify.py'
        script.write_text(f"""
import os, sys
sys.path.insert(0, {str(ROOT/'templates')!r})
from verify_steps import run_steps
def step(name, code='', **kw):
    body = "import os,sys,time; open(sys.argv[1],'a').write(sys.argv[2]+chr(10)); time.sleep({DELAY}); " + code
    return dict(name=name, argv=[sys.executable, '-c', body, {str(f.root/'count')!r}, name], **kw)
once = {str(f.root/'once')!r}
pure = dict(reuse={reuse}, inputs=lambda: [__file__])
sys.exit(run_steps([
    step('db'),
    step('backend', **pure),
    step('front', f"p={{once!r}}; ok=os.path.exists(p); open(p,'w').close(); sys.exit(0 if ok else 1)", **pure),
]))
""")
        code = f.run_check('python3 "$DIR/verify.py"', timeout=30)
        folder, = (f.root/'log').glob('verify-L*')
        metas = [dict(l.split('=', 1) for l in (folder/f'{n}.meta').read_text().splitlines()) for n in (1, 2)]
        rows = [json.loads(l) for p in sorted(folder.glob('steps-*.jsonl')) for l in p.read_text().splitlines()]
        return dict(result=(code, [m['exit'] for m in metas], f.git('log', '-1', '--format=%s')),
                    starts=(f.root/'count').read_text().split(),
                    wall=sum(float(m['seconds']) for m in metas),
                    judge=sum(r.get('judge_seconds', 0) for r in rows),
                    verify=efficiency(f.root/'log')['verify']['Q01'])

    def test_verify_retry(self):
        old, new = self.verify_mode(False), self.verify_mode(True)
        self.assertEqual(old['result'], (0, ['1', '0'], 'candidate'))
        self.assertEqual(new['result'], old['result'])
        self.assertEqual(old['starts'], ['db', 'backend', 'front']*2)
        self.assertEqual(new['starts'], ['db', 'backend', 'front', 'db', 'front'])
        for name, m in (('従来', old), ('再利用', new)):
            self.assertEqual((m['verify']['attempts'], m['verify']['retries']), (2, 1))   # 全体再試行は両方1回と数える
            print(f"verify {name}: starts={len(m['starts'])} wall={m['wall']:.2f}s judge={m['judge']:.2f}s")

if __name__ == '__main__':
    unittest.main()
