"""案件ごとにコマンドと入力・成果物の列挙を実装する例。毎回新しくビルドする。
focus/full はビルドなしで実行し、正常終了時に RELAY_REPORT に
{"passed":1,"failed":0,"complete":true} の形式で実際の集計を書く。
inputs はソース・依存定義・設定等を毎回再列挙し、outputs は全成果物を返す。
ログは作業ツリー外の非公開ディレクトリに保存し、再表示にはそのファイルを読む。

run_steps() は、同じ検証の流し直し（VERIFY_CMD の2回目以降）でだけ成功工程を再利用する opt-in の例。
案件の検証スクリプトは次のように工程と依存を宣言し、終了値をそのまま返す（依存先は先に書く）。

    sys.exit(run_steps([
        dict(name='db', argv=['./scripts/reset-db.sh']),   # 副作用あり：reuse を付けない＝毎回実行
        # この例の backend は DB を使わない。DB を使う検査には reuse を付けない。
        dict(name='backend', argv=['./scripts/test-backend.sh'], reuse=True,
             inputs=lambda: tracked('backend'), settings={'python': '3.12'}),
        dict(name='build', argv=['npm', 'run', 'build'], reuse=True,
             inputs=lambda: tracked('frontend'), outputs=lambda: files_under('frontend/dist')),
        dict(name='front', argv=['npm', 'test'], deps=['build'], reuse=True,
             inputs=lambda: tracked('frontend')),
    ]))

tracked()・files_under() は案件が用意する列挙関数（毎回呼び直す）。
reuse=True は「副作用がなく、inputs・依存先の outputs・コマンド・環境・settings・作業ツリーが
同じなら結果も同じ」と案件が保証する工程だけに付ける。外部の状態（DB・ネットワーク・時刻）に
左右される工程、新しく足して性質が分からない工程には付けない。
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


def snapshot(files):
    result = {}
    for name in files():
        path = Path(name).resolve(strict=True)
        with path.open('rb') as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(65536), b''):
                digest.update(chunk)
        result[path] = digest.digest()
    if not result:
        raise ValueError("empty manifest")
    return result


def confirmed_pass(report, stage):
    data = json.loads(report.read_text())
    if not (data['complete'] is True and type(data['passed']) is int and data['passed'] > 0
            and type(data['failed']) is int and data['failed'] == 0):
        raise ValueError('no confirmed pass: ' + stage)


def verify(commands, inputs, outputs, log_root):
    root = Path.cwd().resolve()
    run = Path(tempfile.mkdtemp(dir=log_root)).resolve()
    print(f'log={run}', flush=True)
    source = snapshot(inputs)
    for stage in ('build', 'focus', 'full'):
        if stage != 'build' and (Path.cwd().resolve() != root or
                                 source != snapshot(inputs) or artifacts != snapshot(outputs)):
            raise ValueError('inputs or artifacts changed')
        report = run / (stage + '.json')
        with (run / (stage + '.log')).open('xb') as log:
            subprocess.run(commands[stage], cwd=root, check=True, stdout=log,
                           stderr=subprocess.STDOUT, env=dict(os.environ, RELAY_REPORT=str(report)))
        if stage == 'build':
            artifacts = snapshot(outputs)
            continue
        confirmed_pass(report, stage)
    if source != snapshot(inputs) or artifacts != snapshot(outputs):
        raise ValueError('inputs or artifacts changed')
    return run


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _manifest(files):
    """列挙し直した名前・実体・権限・内容のハッシュ。空や欠けは例外（＝不明）。"""
    names = sorted(str(name) for name in files())
    content = snapshot(lambda: names)
    rows = []
    for name in names:  # 名前ごとに実体を結ぶ（リンクの向き先の入れ替えも変更にする）
        path = Path(name).resolve(strict=True)
        rows.append([name, str(path), path.stat().st_mode, content[path].hex()])
    return _digest(rows)


def _git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout


def _components(step, by_name, root, env):
    """再利用の可否を決める条件ごとのハッシュ。1つでも確定できなければ例外。"""
    program = shutil.which(step['argv'][0], path=env.get('PATH'))
    stat = os.stat(program)  # 見つからなければ例外
    parts = {
        'command': [step['argv'], bool(step.get('report')), os.path.realpath(program),
                    stat.st_size, stat.st_mtime_ns, stat.st_mode],
        'env': sorted(env.items()),
        'settings': step.get('settings'),
        'worktree': [str(root), hashlib.sha256(_git(
            root, 'diff', 'HEAD', '--binary', '--no-ext-diff', '--no-textconv')).hexdigest()],
        'revision': _git(root, 'rev-parse', 'HEAD').decode(),
        'inputs': _manifest(step['inputs']),
        'dependencies': [[d, _manifest(by_name[d]['outputs']) if by_name[d].get('outputs') else None]
                         for d in step.get('deps', ())],
    }
    return {key: _digest(value) for key, value in parts.items()}


def _outputs(step):
    return _manifest(step['outputs']) if step.get('outputs') else None


def _write_record(path, record):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(record))
    os.replace(temp, path)


def run_steps(steps):
    """宣言した順に工程を流し、終了値を返す。失敗した時点で止め、残りは起動しない。

    step のキー：name・argv（リスト。シェルを通さない）は必須。deps（先に宣言した工程名）・
    reuse（既定 False）・inputs / outputs（呼ぶたびに列挙し直す関数）・settings（JSON にできる値）・
    report（True なら RELAY_REPORT の合格集計も必須）は任意。

    再利用するのは、agent-relay が渡す RELAY_VERIFY_ID・RELAY_VERIFY_ATTEMPT・RELAY_VERIFY_DIR があり、
    同じ ID の前の試行で成功し、全条件と成果物が一致し、この試行で依存先をどれも実行していない工程だけ。
    手で流したとき・最初の試行・新しい検証では全工程を実行する。
    """
    by_name = {}
    for step in steps:
        if (step['name'] in by_name or not isinstance(step['argv'], list) or not step['argv']
                or not set(step.get('deps', ())) <= set(by_name)):
            raise ValueError('invalid step: ' + str(step['name']))
        by_name[step['name']] = step
    root = Path.cwd().resolve()
    verify_id = os.environ.get('RELAY_VERIFY_ID', '')
    number = os.environ.get('RELAY_VERIFY_ATTEMPT', '')
    attempt = int(number) if number.isdigit() else 0
    folder = os.environ.get('RELAY_VERIFY_DIR', '')
    folder = Path(folder).resolve() if folder else None
    # 記録先が無い・作業ツリー内のときは再利用しない。
    if not (verify_id and attempt and folder and folder.is_dir()
            and folder != root and root not in folder.parents):
        folder = None
    if folder:
        (folder / 'steps').mkdir(exist_ok=True)
    # 検証ごとの値は工程に見せない（見えない値なので一致の判定からも外せる）。
    env = {k: v for k, v in os.environ.items() if not k.startswith('RELAY_VERIFY_')}

    def history(**row):
        if folder:
            with (folder / f'steps-{attempt}.jsonl').open('a') as stream:
                stream.write(json.dumps(dict(verify_id=verify_id, attempt=attempt, **row)) + '\n')

    executed = set()
    for index, step in enumerate(steps):
        name, started = step['name'], time.monotonic()
        before = record_path = None
        reason = 'no-verification-id' if not folder else 'reuse-not-declared'
        if folder and step.get('reuse') is True:
            record_path = folder / 'steps' / (_digest(name)[:16] + '.json')
            try:
                before = _components(step, by_name, root, env)
                if attempt < 2:
                    reason = 'new-verification'
                elif executed & set(step.get('deps', ())):
                    reason = 'dependency-ran'
                else:
                    try:
                        old = json.loads(record_path.read_text())
                    except (OSError, ValueError):
                        old = None
                    if not (isinstance(old, dict) and old.get('ok') is True and old.get('id') == verify_id
                            and type(old.get('attempt')) is int and 0 < old['attempt'] < attempt
                            and isinstance(old.get('components'), dict)):
                        reason = 'no-record'
                    else:
                        changed = [k for k in before if old['components'].get(k) != before[k]]
                        if old.get('outputs') != _outputs(step):
                            changed.append('outputs')
                        reason = 'changed:' + ','.join(changed) if changed else ''
            except Exception:  # 列挙・git・コマンド解決のどれが失敗しても「不明」として実行する
                before, reason = None, 'unknown'
        judged = round(time.monotonic() - started, 6)
        if not reason:
            print(f"step={name} reused (attempt {old['attempt']})", flush=True)
            history(step=name, action='reused', from_attempt=old['attempt'], judge_seconds=judged)
            continue
        executed.add(name)
        if record_path:
            _write_record(record_path, {'ok': False})  # 流し直しが失敗したら古い成功は使わない
        child_env, report = env, None
        if step.get('report'):
            report = Path(tempfile.mkdtemp(dir=folder)) / 'report.json'
            child_env = dict(env, RELAY_REPORT=str(report))
        print(f'step={name} run ({reason})', flush=True)
        ran_at = time.monotonic()
        try:
            code = subprocess.run(step['argv'], cwd=root, env=child_env).returncode
        except OSError as error:
            print(f'step={name} could not start: {error.strerror}', flush=True)
            code = 127
        if code < 0:
            code = 128 - code
        if code == 0 and report:
            try:
                confirmed_pass(report, name)
            except (OSError, ValueError, KeyError, TypeError):
                print(f'step={name} no confirmed pass', flush=True)
                code = 1
        history(step=name, action='run', reason=reason, exit=code,
                seconds=round(time.monotonic() - ran_at, 6), judge_seconds=judged)
        if code:
            print(f'step={name} failed (exit {code})', flush=True)
            for rest in steps[index + 1:]:
                if executed & set(rest.get('deps', ())):  # 依存先を流した下流の古い成功は残さない
                    executed.add(rest['name'])
                    if folder:
                        _write_record(folder / 'steps' / (_digest(rest['name'])[:16] + '.json'), {'ok': False})
                history(step=rest['name'], action='not-started', reason='earlier-failure')
            return code
        if record_path and before:
            try:  # 実行中に条件が変わった・成果物を確定できない工程は記録しない
                if _components(step, by_name, root, env) == before:
                    _write_record(record_path, {'ok': True, 'id': verify_id, 'attempt': attempt,
                                                'components': before, 'outputs': _outputs(step)})
            except Exception:
                print(f'step={name} not reusable (unknown after run)', flush=True)
    return 0
