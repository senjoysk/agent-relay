"""relay-check-hook と agent-relay の起動引数の軽量テスト（模擬入力・一時領域のみ。claude は起動しない）。
Q03 の実例（テスト出力を直接 tail する再実行）が起動前に拒否され、誤拒否が無いことを確かめる。"""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = Path(__file__).resolve().parents[1]
HOOK = str(ROOT/'bin/relay-check-hook')

def hook(cmd, tool='Bash'):
    r = subprocess.run([sys.executable, '-I', HOOK], input=json.dumps({'tool_name': tool, 'tool_input': {'command': cmd}}),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None

DENY = [
    'python3 -I tests/test_verify_dups.py 2>&1 | tail -20',                     # Q03 の実例
    'python3 -I tests/test_verify_view.py | grep -E "FAIL|ERROR"',
    'cd /x/y && python3 -I tests/test_a.py 2>&1 | head -50',                    # 複合
    'python3 -m unittest discover tests 2>&1 | tail -5',
    'python -m pytest -q tests |& tail',
    'pytest tests/ | grep FAIL',
    'dotnet build 2>&1 | tail -30', 'dotnet test --no-build | grep -i fail',
    'npm test 2>&1 | tail', 'npm run build 2>&1 | head -40', 'CI=1 npm test | grep x',
    'timeout 60 python3 tests/test_a.py | tail', '(python3 tests/test_a.py) 2>&1 | tail',
    'true; python3 tests/test_a.py 2>&1 | sed -n 1,5p',
    'bash -c "python3 tests/test_a.py 2>&1 | tail -3"',
    'bin/relay-check run python3 -I tests/test_a.py 2>&1 | tail -5',            # run の切り捨て
    './bin/relay-check run dotnet test | head',
    'npm run lint 2>&1 | tail -4',                                              # Q37 の実例
    'cd /x/demo && npm run lint 2>&1 | grep -B3 warning', 'npm run-script lint | tail', 'npm run lint |& head -20',
    'pnpm lint | tail', 'pnpm run lint 2>&1 | grep warning', 'yarn lint | tail', 'yarn run lint | tail',
    'npx vitest run 2>&1 | tail -15', 'vitest run | grep FAIL', 'npx --no-install vitest run --reporter=dot | tail',
    'pnpm vitest run | tail', 'pnpm exec vitest run | tail', 'yarn vitest run | head', 'bash -c "npm run lint 2>&1 | tail -4"',
    'python3 bin/relay-check run pytest | grep FAIL', 'python3 -I bin/relay-check run pytest | tail', 'bin/relay-check run x |& tail',
]
ALLOW = [
    'bin/relay-check run python3 -I tests/test_a.py',                            # 修正後の再実行
    'bin/relay-check run python3 -I tests/test_a.py 2>&1',
    'python3 -I bin/relay-check show | tail', 'bin/relay-check show --tail 40', 'bin/relay-check show abc123 --grep FAIL | head -5',
    'python3 -I tests/test_a.py', 'python3 -I tests/test_a.py > out.log 2>&1', 'tail -20 out.log', 'grep FAIL out.log | head',
    'git log --oneline | head', 'ls tests | grep test_', 'zsh -n bin/agent-relay | tail -1', 'git diff --check',
    'python3 -I bin/verify-dups | head',
    'echo "python3 tests/test_a.py | tail"', "git commit -m 'npm test | tail は拒否'", "echo 'pytest | head' | cat",
    'cat <<EOF\npython3 tests/test_a.py | tail\nEOF', 'cat tests/test_a.py | grep def',
    'python3 -I -c "print(1)" | tail', 'grep -r "npm test" . | head', '# python3 tests/test_a.py | tail',
    'npm install | tail', 'dotnet restore | tail', 'bash -c "ls | tail"',
    'bin/relay-check run npm run lint', 'bin/relay-check run npx vitest run', 'bin/relay-check show --grep warning',
    'npm run lint', 'npm run lint > lint.log 2>&1', 'tail -4 lint.log', 'grep -B3 warning lint.log', 'npx vitest run',
    'npm run dev | tail', 'npm run lint:fix', 'npx vitest | tail', 'vitest --watch | tail', 'npx prettier --check . | tail',
    'echo "npm run lint | tail"', "git commit -m 'npm run lint | tail は拒否'", 'grep -rn "vitest run" . | head',
    '',
]

class Hook(unittest.TestCase):
    def test_deny(self):
        for c in DENY:
            with self.subTest(c=c):
                r = hook(c)
                self.assertIsNotNone(r, c)
                o = r['hookSpecificOutput']
                self.assertEqual((o['hookEventName'], o['permissionDecision']), ('PreToolUse', 'deny'))
                self.assertIn('relay-check', o['permissionDecisionReason'])
                self.assertIn('show', o['permissionDecisionReason'])

    def test_allow(self):
        for c in ALLOW:
            with self.subTest(c=c):
                self.assertIsNone(hook(c), c)

    def test_other_tools_and_bad_input_allowed(self):
        self.assertIsNone(hook('pytest | tail', tool='Read'))
        for raw in ('', 'not json', '[]', '{"tool_name":"Bash","tool_input":{"command":5}}'):
            r = subprocess.run([sys.executable, '-I', HOOK], input=raw, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, ''))

    def test_run_reason_differs(self):
        a = hook('bin/relay-check run pytest | tail')['hookSpecificOutput']['permissionDecisionReason']
        b = hook('pytest | tail')['hookSpecificOutput']['permissionDecisionReason']
        self.assertNotEqual(a, b)

    def test_settings_json_adds_only_this_hook(self):
        r = subprocess.run([sys.executable, '-I', HOOK, '--print-settings'], capture_output=True, text=True)
        s = json.loads(r.stdout)
        self.assertEqual(list(s), ['hooks']); self.assertEqual(list(s['hooks']), ['PreToolUse'])
        h = s['hooks']['PreToolUse'][0]
        self.assertEqual(h['matcher'], 'Bash'); self.assertIn('relay-check-hook', h['hooks'][0]['command'])

FAKE_NPM = '''#!/usr/bin/env python3
import os, sys
open(os.environ["COUNT_FILE"], "a").write("x")
print("> lint"); print("/src/a.ts"); print("  3:1  warning  Unexpected any  @typescript-eslint/no-explicit-any")
print("noise"); print("✖ 1 problem (0 errors, 1 warning)")
sys.exit(int(os.environ.get("NPM_EXIT", "0")))
'''

class Measure(unittest.TestCase):
    """小さな偽 npm で Q37 の実例（lint を tail → grep の2回起動）を、run＋show の1回起動と比べる。"""
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.root = Path(t.name)
        (self.root/'bin').mkdir(); (self.root/'tmp').mkdir(); (self.root/'wt').mkdir()
        npm = self.root/'bin/npm'; npm.write_text(FAKE_NPM); npm.chmod(0o755)
        self.count = self.root/'count'
        subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', 'init', '-q'], cwd=self.root/'wt', check=True, capture_output=True)
        self.env = {**os.environ, 'PATH': f"{self.root/'bin'}:{os.environ['PATH']}", 'COUNT_FILE': str(self.count),
                    'RELAY_TMP': str(self.root/'tmp'), 'RELAY_NAME': 'p', 'RELAY_LANE': '1'}

    def sh(self, *a, **env):
        return subprocess.run(list(a), cwd=self.root/'wt', env={**self.env, **env}, capture_output=True, text=True)

    def launches(self):
        return len(self.count.read_text()) if self.count.exists() else 0

    def test_lint_warning_recovered_from_log_with_one_launch(self):
        # 従来: tail -4 のあと警告確認で grep -B3 warning → 起動2回（hook が実例の形を拒否することも確認済み）
        for _ in range(2): self.sh('npm', 'run', 'lint')
        direct = self.launches(); self.count.write_text('')
        rc = str(ROOT/'bin/relay-check')
        r = self.sh(sys.executable, rc, 'run', 'npm', 'run', 'lint')
        self.assertEqual(r.returncode, 0)                                     # 成功時（警告のみ）の終了値
        g = self.sh(sys.executable, rc, 'show', '--grep', 'warning')
        self.assertEqual(g.returncode, 0); self.assertIn('no-explicit-any', g.stdout); self.assertIn('1 warning', g.stdout)
        self.assertEqual((direct, self.launches()), (2, 1))
        f = self.sh(sys.executable, rc, 'run', 'npm', 'run', 'lint', NPM_EXIT='2')   # 失敗コードを保つ
        self.assertEqual(f.returncode, 2)
        self.assertEqual(self.launches(), 2)                                  # 修正後（再実行）は必ず起動する

class Launch(unittest.TestCase):
    """agent-relay の relay_check_prepare / prompt_note を関数だけ取り出して確かめる（claude も案件も起動しない）。"""
    def run_fn(self, enabled, tmp):
        src = (ROOT/'bin/agent-relay').read_text()
        a = src.index('relay_check_prepare() {'); b = src.index('\nrelay_check_prompt_note() {')
        e = src.index('\n}\n', b) + 3
        script = (f'SCRIPT_DIR={ROOT}/bin\n{src[a:e]}\n'
                  + ('RELAY_CHECK_HOOK=1\n' if enabled else '') +
                  f'relay_check_prepare {tmp}\nprint -r -- "ARGS:${{(j: :)RC_HOOK_ARGS}}"\nprint -r -- "PATH:$RC_PATH"\nrelay_check_prompt_note\n')
        env = {k: v for k, v in os.environ.items() if k != 'RELAY_CHECK_HOOK'}
        return subprocess.run(['zsh', '-c', script], capture_output=True, text=True, env=env)

    def test_default_disabled_and_enabled(self):
        with tempfile.TemporaryDirectory() as t:
            r = self.run_fn(False, t)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('ARGS:\n', r.stdout); self.assertIn('PATH:' + os.environ['PATH'] + '\n', r.stdout)
            self.assertNotIn('relay-check', r.stdout); self.assertFalse(os.path.exists(t + '/relay-check-hook.json'))
            r = self.run_fn(True, t)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f'ARGS:--settings {t}/relay-check-hook.json', r.stdout)
            self.assertIn(f'PATH:{ROOT}/bin:', r.stdout); self.assertIn('relay-check run', r.stdout)
            self.assertIn('PreToolUse', Path(t, 'relay-check-hook.json').read_text())

    def test_three_claude_launch_sites_use_it(self):
        src = (ROOT/'bin/agent-relay').read_text()
        lines = [l for l in src.splitlines() if '"$CLAUDE_BIN" -p' in l]
        self.assertEqual(len(lines), 3)
        for l in lines:
            self.assertIn('"${RC_HOOK_ARGS[@]}"', l); self.assertIn('PATH="$RC_PATH"', l)
        self.assertEqual(src.count('relay_check_prepare "$work_tmp"'), 3)

if __name__ == '__main__':
    unittest.main()
