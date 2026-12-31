import datetime
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / 'bin'
DASH_DIR = ROOT / 'dashboard'
sys.path.insert(0, str(DASH_DIR))

import build as dash_build
import done_status_view as dsv
import hearings
import now as dash_now
import serve as dash_serve

HEADER = """| # | 質問 | 相手 | 優先 | 状態 | 回答・メモ |
|---|---|---|---|---|---|
"""


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _git(repo, *args):
    res = subprocess.run(
        ['git', '-C', str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'},
    )
    if res.returncode != 0:
        raise AssertionError(f'git {args} failed: {res.stderr}')
    return res.stdout.strip()


def _init_repo(repo_dir):
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, 'init', '-b', 'main')
    _git(repo_dir, 'config', 'user.name', 'Test User')
    _git(repo_dir, 'config', 'user.email', 'test@example.com')
    (repo_dir / 'README.md').write_text('# demo\n', encoding='utf-8')
    _git(repo_dir, 'add', '-A')
    _git(repo_dir, 'commit', '-m', 'init')
    return _git(repo_dir, 'rev-parse', 'HEAD')


def _run_cmd(cmd, env=None):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env or {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'},
    )


class DoneStatusTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(lambda: shutil.rmtree(self._tmp.name, ignore_errors=True))
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / 'home'
        self.proj = self.home / 'demo'
        self.proj.mkdir(parents=True)
        self.repo = self.tmp / 'repo'
        self.base_oid = _init_repo(self.repo)
        (self.proj / 'config').write_text(f'REPO="{self.repo}"\n', encoding='utf-8')
        (self.proj / 'dashboard.json').write_text(
            json.dumps({
                'title': 'demo dashboard',
                'goal': 'demo goal',
                'hearings': {'file': 'docs/questions.md', 'aliases': ['担当者']},
                'scope': [],
            }, ensure_ascii=False),
            encoding='utf-8',
        )
        (self.proj / 'queue.md').write_text(
            '次の番号：Q20\n\n## 次にやる\n- Q10 タスクA\n- Q11 タスクB\n- Q12 タスクC\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q01 導入前の完了項目\n',
            encoding='utf-8',
        )

    def _make_lane(self, n, item, state_text, done_text='', dec_text='', new_text='', notes_text=''):
        ld = self.proj / 'lanes' / str(n)
        ld.mkdir(parents=True, exist_ok=True)
        (ld / 'item').write_text(item + '\n', encoding='utf-8')
        (ld / 'state').write_text(state_text, encoding='utf-8')
        (ld / 'done.md').write_text(done_text, encoding='utf-8')
        (ld / 'decisions.md').write_text(dec_text, encoding='utf-8')
        (ld / 'new.md').write_text(new_text, encoding='utf-8')
        (ld / 'notes.md').write_text(notes_text, encoding='utf-8')
        return ld

    def test_author_decision_variants(self):
        module = _load_module('relay_done_author', BIN_DIR / 'relay-done')
        memo = ("## こちらで決めたこと（了承待ち）\n- なし（該当なし）\n"
                "- 通知先は\n  担当者のみ\n- 締め日を変更\n  （了承済み）\n"
                "## 次の節\n- 補足\n## こちらで決めたこと (確認中)\n1. 集計は翌日\n")
        self.assertEqual(list(module.author_decisions(memo)), ['通知先は 担当者のみ', '集計は翌日'])

    def test_review_reuses_checks_without_losing_unanswered_items(self):
        module = _load_module('relay_done_repeat', BIN_DIR / 'relay-done')
        rec = dict(checks=[], next_check_seq=1, completion_id='demo', decision_tracking=True)
        def review(gen, rows):
            findings = [dict(severity='undeclared_decision', id=i, title=t, actual=t, location='demo.py')
                        for i, t in rows]
            module._apply_intent_review_checks(rec, 'demo', dict(status='ok', findings=findings), gen, '')
        review(1, [('F1', '当月のみ'), ('F2', '管理者のみ'), ('F3', '未入力はゼロ')])
        first, second, third = rec['checks']
        second.update(state='resolved', human_answer='承認')
        third.update(state='linked', human_answer='変更', linked_item='Q2')
        review(2, [('C1', '今月に限る'), ('C2', '管理者限定'), ('C3', '空なら0'), ('F1', '切り捨て')])
        review(3, [])
        self.assertEqual(len(rec['checks']), 4)
        self.assertEqual(first['state'], 'open')
        self.assertIn('今月に限る', first['text'])
        self.assertIn('管理者のみ', second['text'])
        self.assertEqual(second['human_answer'], '承認')
        self.assertEqual(third['linked_item'], 'Q2')

    def test_no_retroactive_decisions(self):
        module = _load_module('relay_done_legacy', BIN_DIR / 'relay-done')
        old = dict(checks=[], next_check_seq=1, completion_id='demo')
        finding = dict(severity='undeclared_decision', title='終了分を含める',
                       actual='一覧に表示', location='app.py')
        module._apply_intent_review_checks(old, 'demo', dict(status='ok', findings=[finding]), 1, '')
        self.assertEqual(dsv.derive_status(old), 'done')

    def test_decision_review_and_answers(self):
        ld = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: 外観\n', '- Q10 完了',
                             '整数に丸める')
        (ld / 'intent.md').write_text('## こちらで決めたこと\n- 非公開にする\n- なし\n- 了承済み 通知する\n## 注意\n- 補足')
        (ld / 'line').write_text('Q10 当月分を集計')
        findings = [dict(severity='undeclared_decision', title=title, actual='一覧にも表示',
                         location='demo.py') for title in ('整数に丸める', '終了分も含める')]
        findings.append(dict(severity='note', title='配色'))
        (ld / 'intent_review_result.json').write_text(json.dumps(dict(status='ok', findings=findings)))
        def run(action, *args):
            return _run_cmd([str(BIN_DIR / 'relay-done'), action, str(self.proj), *args])
        r = _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue'])
        self.assertEqual(r.returncode, 0, r.stderr)
        for _ in range(2):
            r = run('record', str(self.repo), str(ld / 'finish-state.json'))
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(dsv.load_ledger(self.proj)[1]['items']['Q10']['item_line'], 'Q10 当月分を集計')
        self.assertEqual(run('resolve', 'Q10', '--all').returncode, 0)
        item = json.loads(run('show', 'Q10', '--json').stdout)
        checks = [c for c in item['checks'] if c['state'] == 'open']
        self.assertEqual([c['kind'] for c in checks],
                         ['provisional_decision', 'provisional_decision', 'undeclared_decision'])
        self.assertIn('demo.py', checks[-1]['text'])
        for opts in ([], ['--human-answer', '  ', '--outcome', 'kept'],
                     ['--human-answer', '承認'], ['--human-answer', '変更', '--outcome', 'changed']):
            self.assertNotEqual(run('resolve', 'Q10', 'C1', *opts).returncode, 0)
        self.assertEqual(run('resolve', 'Q10', 'C1', '--human-answer', '端数処理を承認',
                             '--outcome', 'kept', '確認メモ').returncode, 0)
        self.assertIn('確認メモ', run('show', 'Q10').stdout)
        self.assertIn('端数処理を承認', run('show', 'Q10').stdout)
        self.assertNotEqual(run('link', 'Q10', 'Q11', 'C2', '--cause', 'その他').returncode, 0)
        self.assertEqual(run('link', 'Q10', 'Q11', 'C2', '--human-answer', '公開する',
                             '--cause', 'その他', '修正メモ').returncode, 0)
        self.assertIn('修正メモ', run('show', 'Q10').stdout)
        week = next(iter(json.loads(run('list', '--weekly').stdout).values()))
        self.assertEqual(week['causes'], {'その他': 1})
        self.assertEqual(week['kept_percent'], 50)

    def test_detection_three_conditions_and_hearing_diff_edges(self):
        # base に質問表を作成（#1 既存、#2 既存）
        qfile = self.repo / 'docs' / 'questions.md'
        qfile.parent.mkdir(parents=True, exist_ok=True)
        qfile.write_text(
            HEADER
            + '| 1 | 既存質問1 | 担当者 | A | 未回答 | |\n'
            + '| #2 | 既存質問2 | 他 | B | 未回答 | 参照 #99 |\n',
            encoding='utf-8',
        )
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', 'add questions')
        base = _git(self.repo, 'rev-parse', 'HEAD')

        # head で #2 を編集、裸の 4 と #5 を新規追加（本文中に #88 参照あり）、src に【仮 #6】追加
        qfile.write_text(
            HEADER
            + '| 1 | 既存質問1 | 担当者 | A | 未回答 | |\n'
            + '| #2 | 既存質問2（更新） | 他 | B | 回答済 | 参照 #99 |\n'
            + '| 4 | 新規質問4 | 担当者 | A | 未 | 参照 #88 |\n'
            + '| #5 | 新規質問5 | 他 | B | 未回答 | |\n',
            encoding='utf-8',
        )
        src = self.repo / 'src' / 'app.py'
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text('# 【仮 #6 暫定仕様】\n# 【仮 #100 すでにdecisionsにある】\n', encoding='utf-8')
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', 'q10 work')
        head = _git(self.repo, 'rev-parse', 'HEAD')

        ld = self._make_lane(
            1, 'Q10',
            'CONTINUE\nPUBLISH: viewer\nCHECK: 画面表示を確認\n一般申し送り：対象外\n',
            done_text='- Q10 実装完了。監督に頼むこと：画面確認\n',
            dec_text='- Q10 #100：判定方法 ／ 暫定案：a\n',
        )
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'merge-receipt', 'prepare', str(ld), str(self.repo), base, head]).returncode, 0)
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'merge-receipt', 'commit', str(ld)]).returncode, 0)
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue']).returncode, 0)

        # opt-in diff paths ありで record
        rec = _run_cmd([
            str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo),
            str(ld / 'finish-state.json'), '--provisional-diff-paths', 'src',
        ])
        self.assertEqual(rec.returncode, 0, rec.stderr)

        st, data, err = dsv.load_ledger(self.proj)
        self.assertEqual(st, 'ok', err)
        item = data['items']['Q10']
        self.assertEqual(dsv.derive_status(item), 'provisional')
        checks = item['checks']
        # 1) decisions.md (#100), 2) diff provisional (#6 のみ。#100 は重複除外),
        # 3) hearing_added (4 と 5 のみ。2 は更新なので除外、#88/#99 参照も除外),
        # 4) state prefix (PUBLISH は operational_task、CHECK は manual_check。一般申し送り・done.md自由文は除外)
        kinds_sources = [(c['kind'], c['source'], c['hearing_ids']) for c in checks]
        self.assertIn(('provisional_decision', 'decisions.md', [100]), kinds_sources)
        self.assertIn(('provisional_decision', 'git_diff:provisional', [6]), kinds_sources)
        self.assertIn(('hearing_added', 'git_diff:hearings', [4]), kinds_sources)
        self.assertIn(('hearing_added', 'git_diff:hearings', [5]), kinds_sources)
        self.assertIn(('operational_task', 'state:PUBLISH', []), kinds_sources)
        self.assertIn(('manual_check', 'state:CHECK', []), kinds_sources)
        self.assertEqual(len([c for c in checks if c['kind'] == 'hearing_added']), 2)
        self.assertEqual(len([c for c in checks if c['kind'] == 'manual_check']), 1)
        self.assertEqual(len([c for c in checks if c['kind'] == 'operational_task']), 1)
        self.assertEqual(len(checks), 6)

    def test_hearing_base_broken_creates_manual_check_without_fake_ids(self):
        qfile = self.repo / 'docs' / 'questions.md'
        qfile.parent.mkdir(parents=True, exist_ok=True)
        qfile.write_text('壊れた表（ヘッダなし）\n', encoding='utf-8')
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', 'broken base')
        base = _git(self.repo, 'rev-parse', 'HEAD')

        qfile.write_text(HEADER + '| 1 | 正常化 | 担当者 | A | 未回答 | |\n', encoding='utf-8')
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', 'fixed head')
        head = _git(self.repo, 'rev-parse', 'HEAD')

        ld = self._make_lane(1, 'Q10', 'CONTINUE\n', done_text='- Q10 修正\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'merge-receipt', 'prepare', str(ld), str(self.repo), base, head])
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'merge-receipt', 'commit', str(ld)])
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue'])
        rec = _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld / 'finish-state.json')])
        self.assertEqual(rec.returncode, 0, rec.stderr)

        _, data, _ = dsv.load_ledger(self.proj)
        checks = data['items']['Q10']['checks']
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]['kind'], 'manual_check')
        self.assertEqual(checks[0]['source'], 'hearings_parse_error')

    def test_non_completion_events_are_not_recorded(self):
        # 1) done.md 空（継続）
        ld1 = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: 途中\n', done_text='')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld1), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld1 / 'finish-state.json')])
        # 2) STOP
        ld2 = self._make_lane(2, 'Q11', 'STOP: Q11 確認が必要\nCHECK: 何か\n', done_text='- Q11 途中\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld2), 'stop_skip'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld2 / 'finish-state.json')])
        # 3) inbox
        ld3 = self._make_lane(3, 'inbox', 'CONTINUE\n', done_text='- inbox 受付\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld3), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld3 / 'finish-state.json')])

        st, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(st, 'missing')
        self.assertEqual(data['items'], {})

    def test_finish_lane_idempotent_crash_recovery_and_merge_receipt(self):
        # merge-receipt prepare -> merge -> (commit前に落ちた模擬) -> check
        _git(self.repo, 'checkout', '-b', 'relay/lane1')
        (self.repo / 'a.txt').write_text('hello\n', encoding='utf-8')
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', 'lane1 commit')
        head = _git(self.repo, 'rev-parse', 'HEAD')
        _git(self.repo, 'checkout', 'main')
        base = _git(self.repo, 'rev-parse', 'main')

        ld = self._make_lane(
            1, 'Q10', 'CONTINUE\nCHECK: テスト確認\n',
            done_text='- Q10 完了\n',
            dec_text='- Q10 #200：仮決め\n',
            new_text='- Q?1 後続タスク\n',
        )
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'merge-receipt', 'prepare', str(ld), str(self.repo), base, head]).returncode, 0)
        _git(self.repo, 'merge', '--ff-only', 'relay/lane1')
        cur_main = _git(self.repo, 'rev-parse', 'main')
        chk = _run_cmd([str(BIN_DIR / 'relay-ops'), 'merge-receipt', 'check', str(ld), cur_main])
        self.assertEqual(chk.returncode, 0)
        self.assertEqual(chk.stdout.strip(), 'ALREADY_MERGED')
        receipt = json.loads((ld / 'merge-receipt.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['state'], 'committed')
        self.assertEqual(receipt['commits'], [head])

        # finish-lane を 2 回呼んでも queue.md・decisions.md・Q?1 採番が二重適用されない
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue']).returncode, 0)
        q_once = (self.proj / 'queue.md').read_text(encoding='utf-8')
        d_once = (self.proj / 'decisions.md').read_text(encoding='utf-8')
        self.assertIn('- Q20 後続タスク', q_once)
        self.assertEqual(q_once.count('- Q10 完了'), 1)
        self.assertEqual(d_once.count('#200'), 1)

        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue']).returncode, 0)
        self.assertEqual((self.proj / 'queue.md').read_text(encoding='utf-8'), q_once)
        self.assertEqual((self.proj / 'decisions.md').read_text(encoding='utf-8'), d_once)

        # record 実行 → resolve → 同じ completion_id で再 record しても resolved が保持される
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld / 'finish-state.json')]).returncode, 0)
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'resolve', str(self.proj), 'Q10', 'C1', 'OK', '--human-answer', '了承', '--outcome', 'kept']).returncode, 0)
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld / 'finish-state.json')]).returncode, 0)
        _, data, _ = dsv.load_ledger(self.proj)
        c1 = next(c for c in data['items']['Q10']['checks'] if c['id'] == 'C1')
        self.assertEqual(c1['state'], 'resolved')
        self.assertEqual(len(data['items']['Q10']['checks']), 2)

        # 異なる completion_id（再投入・再完了）で同じ fingerprint が再発すると新しい open check が足される（R14）
        fstate = json.loads((ld / 'finish-state.json').read_text(encoding='utf-8'))
        fstate['done_payload']['completion_id'] = 'Q10:new_event_123456'
        (ld / 'finish-state.json').write_text(json.dumps(fstate, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld / 'finish-state.json')]).returncode, 0)
        _, data2, _ = dsv.load_ledger(self.proj)
        open_c = [c for c in data2['items']['Q10']['checks'] if c['state'] == 'open']
        self.assertEqual(len(open_c), 3)  # 旧 C2 + 新イベントの 2 件

    def test_link_validation_forward_propagation_and_reopen_reverse_propagation(self):
        # Q10（要確認 1 件）と Q11（要確認 1 件）を作成
        ld10 = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: 確認10\n', done_text='- Q10 完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld10), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld10 / 'finish-state.json')])

        # 自己リンク・不在・止めたものは拒否（直接 resolve 案内の行き止まり文言を出さない）
        self.assertNotEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q10', 'Q10']).returncode, 0)
        r_miss = _run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q10', 'Q999'])
        self.assertNotEqual(r_miss.returncode, 0)
        self.assertNotIn('直接 resolve', r_miss.stderr)

        # Q10 -> Q11（次にやる）へリンク
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q10', 'Q11', '修正待ち']).returncode, 0)

        # Q11 を仮完了（CHECK 1 件）で完了 → Q10 はまだ linked のまま
        ld11 = self._make_lane(2, 'Q11', 'CONTINUE\nCHECK: 確認11\n', done_text='- Q11 完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld11), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld11 / 'finish-state.json')])
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'provisional')
        self.assertEqual(data['items']['Q10']['checks'][0]['state'], 'linked')

        # 循環リンク Q11 -> Q10 は拒否
        self.assertNotEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q11', 'Q10']).returncode, 0)

        # Q11 -> Q12 へリンクし、Q12 をチェック 0 件で即 done（R12）→ Q11・Q10 が 2 段連鎖で自動 done！
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q11', 'Q12']).returncode, 0)
        ld12 = self._make_lane(3, 'Q12', 'CONTINUE\n', done_text='- Q12 完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld12), 'continue'])
        rec12 = _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld12 / 'finish-state.json')])
        self.assertEqual(rec12.returncode, 0, rec12.stderr)

        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q12']), 'done')
        self.assertEqual(dsv.derive_status(data['items']['Q11']), 'done')
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'done')
        self.assertEqual(data['items']['Q11']['checks'][0]['resolved_by'], 'Q12')
        self.assertEqual(data['items']['Q10']['checks'][0]['resolved_by'], 'Q11')

        # Q12 を reopen → Q11・Q10 へ連鎖逆伝播（R5）
        reop = _run_cmd([str(BIN_DIR / 'relay-done'), 'reopen', str(self.proj), 'Q12', '追加の不具合が見つかった'])
        self.assertEqual(reop.returncode, 0, reop.stderr)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q12']), 'provisional')
        self.assertEqual(dsv.derive_status(data['items']['Q11']), 'provisional')
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'provisional')
        self.assertEqual(data['items']['Q11']['checks'][0]['state'], 'linked')
        self.assertEqual(data['items']['Q10']['checks'][0]['state'], 'linked')

        # unlink で Q10 を open に戻す
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'unlink', str(self.proj), 'Q10']).returncode, 0)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(data['items']['Q10']['checks'][0]['state'], 'open')
        self.assertIsNone(data['items']['Q10']['checks'][0]['linked_item'])

        # legacy_done（Q01）の reopen（R13）
        leg = _run_cmd([str(BIN_DIR / 'relay-done'), 'reopen', str(self.proj), 'Q01', '過去項目の再確認'])
        self.assertEqual(leg.returncode, 0, leg.stderr)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(data['items']['Q01']['origin'], 'legacy_reopen')
        self.assertEqual(data['items']['Q01']['completion_id'], 'legacy:Q01')
        self.assertEqual(dsv.derive_status(data['items']['Q01']), 'provisional')

    def test_linked_target_canceled_or_stopped_shows_attention(self):
        ld10 = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: 確認\n', done_text='- Q10 完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld10), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld10 / 'finish-state.json')])
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q10', 'Q11']).returncode, 0)

        # Q11 が notes.md で取り消された場合：自動解消せず attention 表示
        ld12 = self._make_lane(2, 'Q12', 'CONTINUE\n', done_text='- Q12 完了\n', notes_text='Q11 取り消し：不要になった\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld12), 'continue'])
        view = dsv.build_view(self.proj)
        q10 = next(x for x in view['items'] if x['id'] == 'Q10')
        self.assertEqual(q10['checks'][0]['state'], 'linked')
        self.assertEqual(q10['checks'][0]['linked_target_state'], 'canceled')
        self.assertEqual(q10['checks'][0]['category'], 'attention')

    def test_hearing_five_states_dashboard_and_readonly_serve(self):
        qfile = self.repo / 'docs' / 'questions.md'
        qfile.parent.mkdir(parents=True, exist_ok=True)
        qfile.write_text(
            HEADER
            + '| 10 | 質問10 | 担当者 | A | 未回答 | 暫定案：a |\n'
            + '| 11 | 質問11 | 担当者 | A | 回答済 | a で確定 |\n',
            encoding='utf-8',
        )
        ld10 = self._make_lane(
            1, 'Q10', 'CONTINUE\n', done_text='- Q10 完了\n',
            dec_text='- Q10 #10：未決の問い\n- Q10 #11：回答済の問い\n- Q10 #99：消えた問い\n',
        )
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld10), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld10 / 'finish-state.json')])

        # キャッシュあり → 5 状態突合
        hearings.refresh_hearings_cache(self.proj, self.repo)
        view = dsv.build_view(self.proj)
        by_cid = {c['id']: c for c in view['items'][0]['checks']}
        self.assertEqual(by_cid['C1']['category'], 'hearing_waiting')
        self.assertEqual(by_cid['C2']['category'], 'answered_ready')  # 自動クローズしない！
        self.assertEqual(by_cid['C3']['category'], 'attention')       # missing は異常扱い！
        self.assertEqual(by_cid['C3']['hearings'][0]['status'], 'missing')
        self.assertEqual(view['related_by_hearing']['10'], ['Q10'])

        # build.py で相互表示と KPI・パネルが出る
        old_home = dash_build.HOME_DIR
        old_now_home = dash_now.HOME_DIR
        try:
            dash_build.HOME_DIR = str(self.home)
            dash_now.HOME_DIR = str(self.home)
            dash_build.main('demo')
        finally:
            dash_build.HOME_DIR = old_home
            dash_now.HOME_DIR = old_now_home
        html_out = (self.proj / 'dashboard.html').read_text(encoding='utf-8')
        self.assertIn('id="done-status-panel"', html_out)
        self.assertIn('id="kpi-queue-provisional"', html_out)
        self.assertIn('回答あり・対処待ち', html_out)
        self.assertIn('関連：Q10', html_out)
        self.assertIn('class="ds-card"', html_out)
        # 仮完了・要確認セクションは #queue-overview（「いま」とキュー2列）の下に配置される
        self.assertGreater(
            html_out.index('id="done-status-section"'),
            html_out.index('id="queue-overview"'),
        )

        # done_status_view.build_view 自体は config を一切 source せず・ファイルも作らない（B6）
        marker = self.tmp / 'config_sourced'
        (self.proj / 'config').write_text(f'REPO="{self.repo}"\ntouch "{marker}"\n', encoding='utf-8')
        before_files = sorted(p.name for p in self.proj.iterdir())
        view_pure = dsv.build_view(self.proj)
        self.assertEqual(view_pure['state'], 'ok')
        self.assertFalse(marker.exists())
        self.assertEqual(sorted(p.name for p in self.proj.iterdir()), before_files)

        # serve.py の GET は案件フォルダへ一切ファイルを書かない（読み取り専用契約）
        (self.proj / 'config').write_text(f'REPO="{self.repo}"\n', encoding='utf-8')
        for path in ('/', '/api/projects', '/project/demo/dashboard-now.js', '/project/demo/dashboard.html'):
            code, _, body, _ = dash_serve.dispatch_request(str(self.home), 'GET', path)
            self.assertEqual(code, 200, path)
            self.assertTrue(body)
        self.assertEqual(sorted(p.name for p in self.proj.iterdir()), before_files)

        # 破損した done-status.json でも serve.py は落ちずにエラー表示（R7）
        (self.proj / 'done-status.json').write_text('{broken json', encoding='utf-8')
        code, _, body, _ = dash_serve.dispatch_request(str(self.home), 'GET', '/')
        self.assertEqual(code, 200)
        self.assertIn('読めない', body.decode('utf-8'))

    def test_repair_and_service_preflight_finishing_phase(self):
        ld = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: 修復テスト\n', done_text='- Q10 完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue'])
        (ld / 'phase').write_text('finishing\n', encoding='utf-8')
        (ld / 'done_record_fails').write_text('2\n', encoding='utf-8')

        svc = _load_module('relay_service_mod', BIN_DIR / 'relay-service')
        cfg = {'repo': str(self.repo), 'lanes': 1, 'lane_root': str(self.tmp / 'lanes')}
        ok, why, _ = svc.recovery_preflight_check(str(self.proj), 'demo', cfg)
        self.assertTrue(ok, why)

        (ld / 'done_record_fails').write_text('3\n', encoding='utf-8')
        ok2, why2, code2 = svc.recovery_preflight_check(str(self.proj), 'demo', cfg)
        self.assertFalse(ok2)
        self.assertEqual(code2, 'recovery_unsafe')
        self.assertIn('done-status repair', why2)

        # repair コマンドで修復され phase が reaped に進む
        rep = _run_cmd([str(BIN_DIR / 'relay-done'), 'repair', str(self.proj), str(self.repo)])
        self.assertEqual(rep.returncode, 0, rep.stderr)
        self.assertEqual((ld / 'phase').read_text(encoding='utf-8').strip(), 'reaped')
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'provisional')

    def test_agent_relay_cli_done_status_end_to_end(self):
        env = {
            **os.environ,
            'AGENT_RELAY_HOME': str(self.home),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': '/dev/null',
        }
        ld = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: E2E確認\n', done_text='- Q10 完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue'], env=env)
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld / 'finish-state.json')], env=env)

        r_list = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'done-status'], env=env)
        self.assertEqual(r_list.returncode, 0, r_list.stderr)
        self.assertIn('Q10 [仮完了]', r_list.stdout)

        r_show = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'done-status', 'show', 'Q10'], env=env)
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        self.assertIn('E2E確認', r_show.stdout)

        r_res = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'done-status', 'resolve', 'Q10', 'C1', '確認済'], env=env)
        self.assertEqual(r_res.returncode, 0, r_res.stderr)
        self.assertIn('done', r_res.stdout)

    def test_publish_operational_tasks_separated_grouped_and_resolved(self):
        # Q10: PUBLISH: viewer のみ → チェック済・公開待ち（publish_pending）＋運用タスク
        ld10 = self._make_lane(1, 'Q10', 'CONTINUE\nPUBLISH: viewer\n', done_text='- Q10 画面修正完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld10), 'continue'])
        rec10 = _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld10 / 'finish-state.json')])
        self.assertEqual(rec10.returncode, 0, rec10.stderr)
        self.assertIn('Q10: publish_pending', rec10.stdout)
        self.assertIn('運用タスク 1件', rec10.stdout)

        # Q11: PUBLISH: viewer + CHECK: 確認内容 → 仮完了（要確認1件、運用タスクは別枠）
        ld11 = self._make_lane(
            2, 'Q11', 'CONTINUE\nPUBLISH: viewer\nCHECK: 出力フォーマットの見た目を確認\n',
            done_text='- Q11 帳票出力を実装\n',
        )
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld11), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld11 / 'finish-state.json')])

        # Q12: 旧データ互換（kind='manual_check', source='state:PUBLISH'）を直接混ぜても運用タスクとして分離される
        st, raw, err = dsv.load_ledger(self.proj)
        self.assertEqual(st, 'ok', err)
        raw['items']['Q12'] = {
            'origin': 'finish',
            'completion_id': 'Q12:legacy_pub',
            'finished_at': '2026-12-27 09:00:00',
            'base_oid': None,
            'head_oid': None,
            'commits': [],
            'summary': 'Q12 API調整',
            'next_check_seq': 2,
            'checks': [{
                'id': 'C1',
                'fingerprint': 'state_prefix:PUBLISH:legacy',
                'completion_id': 'Q12:legacy_pub',
                'kind': 'manual_check',
                'source': 'state:PUBLISH',
                'hearing_ids': [],
                'text': 'PUBLISH: api',
                'state': 'open',
                'linked_item': None,
                'note': '',
                'created_at': '2026-12-27 09:00:00',
                'resolved_at': None,
                'resolved_by': None,
            }],
        }
        (self.proj / 'done-status.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')

        view = dsv.build_view(self.proj)
        # Q10 と Q12 は公開待ち（publish_pending）、仮完了は Q11 のみ、完全完了は 0
        self.assertEqual(view['counts']['provisional'], 1)
        self.assertEqual(view['counts']['publish_pending'], 2)
        self.assertEqual(view['counts']['done'], 0)
        self.assertEqual([it['id'] for it in view['items']], ['Q11'])
        self.assertEqual(len(view['items'][0]['checks']), 1)
        self.assertEqual(view['items'][0]['checks'][0]['display_text'], '出力フォーマットの見た目を確認')
        # 運用タスクは viewer(2件: ready=Q10, blocked=Q11) と api(1件: ready=Q12) の 2 グループに集約
        self.assertEqual(view['counts']['tasks'], 2)
        self.assertEqual(view['counts']['task_entries'], 3)
        by_label = {t['label']: t for t in view['tasks']}
        self.assertEqual(by_label['viewer']['count'], 2)
        self.assertEqual([x['id'] for x in by_label['viewer']['ready_items']], ['Q10'])
        self.assertEqual([x['id'] for x in by_label['viewer']['blocked_items']], ['Q11'])
        self.assertEqual(by_label['api']['count'], 1)

        # Q11 に対し C番号省略で resolve すると、運用タスク(C1)ではなく要確認(C2)だけが解消され publish_pending になる
        r_res11 = _run_cmd([str(BIN_DIR / 'relay-done'), 'resolve', str(self.proj), 'Q11', '確認OK'])
        self.assertEqual(r_res11.returncode, 0, r_res11.stderr)
        self.assertIn('C2', r_res11.stdout)
        self.assertIn('publish_pending', r_res11.stdout)

        # resolve-tasks: 2種類残っているので引数なしは安全にエラー
        r_amb = _run_cmd([str(BIN_DIR / 'relay-done'), 'resolve-tasks', str(self.proj)])
        self.assertNotEqual(r_amb.returncode, 0)
        self.assertIn('複数ある', r_amb.stderr)

        # キーワード viewer 指定で 2 件を一括消化 → Q10・Q11 が完全完了（done）になる
        r_v = _run_cmd([str(BIN_DIR / 'relay-done'), 'resolve-tasks', str(self.proj), 'viewer', '公開済'])
        self.assertEqual(r_v.returncode, 0, r_v.stderr)
        self.assertIn('2件', r_v.stdout)
        view2 = dsv.build_view(self.proj)
        self.assertEqual(view2['counts']['tasks'], 1)
        self.assertEqual(view2['counts']['publish_pending'], 1)
        self.assertEqual(view2['counts']['done'], 2)
        self.assertEqual(view2['tasks'][0]['label'], 'api')

        # 残り 1 種類（api）になったので CLI 経由・引数なしで一括消化 → 全 3 件が完全完了（done）
        env = {
            **os.environ,
            'AGENT_RELAY_HOME': str(self.home),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': '/dev/null',
        }
        r_cli = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'done-status', 'resolve-tasks'], env=env)
        self.assertEqual(r_cli.returncode, 0, r_cli.stderr)
        self.assertIn('1件', r_cli.stdout)
        view3 = dsv.build_view(self.proj)
        self.assertEqual(view3['counts']['tasks'], 0)
        self.assertEqual(view3['counts']['publish_pending'], 0)
        self.assertEqual(view3['counts']['done'], 3)

    def test_dashboard_html_and_js_render_done_status_cards_and_tasks(self):
        ld10 = self._make_lane(
            1, 'Q10', 'CONTINUE\nPUBLISH: viewer\nCHECK: 画面レイアウトを確認\n',
            done_text='- Q10 画面実装\n',
        )
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld10), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld10 / 'finish-state.json')])

        old_home = dash_build.HOME_DIR
        old_now_home = dash_now.HOME_DIR
        try:
            dash_build.HOME_DIR = str(self.home)
            dash_now.HOME_DIR = str(self.home)
            dash_build.main('demo')
        finally:
            dash_build.HOME_DIR = old_home
            dash_now.HOME_DIR = old_now_home

        html_out = (self.proj / 'dashboard.html').read_text(encoding='utf-8')
        # 運用タスク枠と仮完了カードの両方が表示され、CHECK: prefix は表示上取り除かれている
        self.assertIn('運用タスク（要修正ではない ToDo）', html_out)
        self.assertIn('<b>viewer</b>', html_out)
        self.assertIn('<span class="ds-body">画面レイアウトを確認</span>', html_out)
        self.assertNotIn('<span class="ds-body">CHECK:', html_out)
        # 簡易表示（serve.py）でも「止めたもの」の下に「仮完了・要確認」がある
        code, _, body, _ = dash_serve.dispatch_request(str(self.home), 'GET', '/project/demo/dashboard.html')
        self.assertEqual(code, 200)
        snap = dash_now.snapshot(str(self.proj))
        fallback = dash_serve.render_fallback_project_html('demo', snap, has_dashboard_json=True)
        self.assertGreater(fallback.index('<h2>仮完了・要確認</h2>'), fallback.index('<h2>止めたもの（人が見る）</h2>'))

        # JS の renderDoneStatusPanel を Node で検証（同期描画＋運用タスク＋カード）
        import re as _re
        script = _re.search(r'<script>(.*?)</script>', html_out, _re.S).group(1)
        now_text = (self.proj / 'dashboard-now.js').read_text(encoding='utf-8')
        now_data = json.loads(now_text[len('window.RELAY_NOW = '):].rstrip(';\n'))
        runner = self.tmp / 'run_ds_panel.js'
        runner.write_text(f"""
let panelInner = '';
const panel = {{
  get innerHTML() {{ return panelInner; }},
  set innerHTML(v) {{ panelInner = v; }},
  querySelectorAll: () => [],
  querySelector: () => null,
}};
global.window = {{ RELAY_NOW: {json.dumps(now_data, ensure_ascii=False)} }};
global.document = {{
  querySelectorAll: () => [],
  getElementById: (id) => (id === 'done-status-panel' ? panel : null),
  createElement: () => ({{ remove() {{}} }}),
  addEventListener: () => {{}},
  body: {{ appendChild: () => {{}} }},
}};
global.setInterval = () => {{}};
{script}
renderDoneStatusPanel(window.RELAY_NOW.done_status);
console.log(panelInner);
""", encoding='utf-8')
        res = subprocess.run(['node', str(runner)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('運用タスク（要修正ではない ToDo）', res.stdout)
        self.assertIn('<b>viewer</b>', res.stdout)
        self.assertIn('class="ds-card"', res.stdout)
        self.assertIn('<span class="ds-body">画面レイアウトを確認</span>', res.stdout)

    def test_review_wake_and_resolve_after_loop_stops(self):
        import time
        env = dict(os.environ, AGENT_RELAY_HOME=str(self.home))
        env.pop("RELAY_LANE", None)
        cli = [str(BIN_DIR / 'agent-relay'), 'demo']
        (self.proj / 'queue.md').write_text(
            '次の番号：Q20\n\n## 次にやる\n- Q10 demo\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n')
        result = _run_cmd(cli + ['requester', 'set', 'Q10', 'claude:demo'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        lane = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: demo\n', done_text='- Q10 demo\n')
        for cmd in ([BIN_DIR / 'relay-ops', 'finish-lane', self.proj, lane, 'continue'],
                    [BIN_DIR / 'relay-done', 'record', self.proj, self.repo, lane / 'finish-state.json'],
                    [sys.executable, DASH_DIR / 'build.py', 'demo']):
            result = _run_cmd(cmd, env)
            self.assertEqual(result.returncode, 0, result.stderr)

        def wake(sid='demo', mcp=False, **extra):
            event = dict(session_id=sid, hook_event_name='PostToolUse', tool_name='Bash',
                         tool_input={'command': 'agent-relay demo queue-edit insert --top "- Q? demo"'},
                         tool_response={'stdout': 'queue.md を更新した\nQ10\n'})
            if mcp:
                event.update(tool_name='mcp__agent-relay__relay_queue_insert',
                             tool_input={'project': 'demo'}, tool_response=[{'type': 'text', 'text': 'Q10'}])
            return subprocess.run([sys.executable, '-I', BIN_DIR / 'relay-review-wake'],
                                  input=json.dumps(event), env=dict(env, **extra), timeout=4,
                                  text=True, capture_output=True)

        self.assertEqual(wake('other').returncode, 0)
        self.assertEqual(wake(RELAY_LANE='1').returncode, 0)
        # 1回目は通知し、同一セッションの2回目は二重通知しない
        notice = wake(mcp=False)
        self.assertEqual(notice.returncode, 2, notice.stderr)
        self.assertIn('done-status takeover Q10', notice.stderr)
        self.assertEqual(wake(mcp=True).returncode, 0)

        def counts():
            js = (self.proj / 'dashboard-now.js').read_text()
            return json.loads(js.split(' = ', 1)[1].rstrip(';\n'))['done_status']['counts']

        self.assertEqual(counts()['provisional'], 1)
        result = _run_cmd(cli + ['done-status', 'resolve', 'Q10', 'C1', 'demo'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(wake().returncode, 0)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if counts()['done'] == 1 and '仮完了・要確認なし' in (self.proj / 'dashboard.html').read_text():
                break
            time.sleep(0.1)
        self.assertEqual(counts()['provisional'], 0)
        self.assertIn('仮完了・要確認なし', (self.proj / 'dashboard.html').read_text())

    def test_requester_tracking_handoff_and_publish_pending_cascade(self):
        env = {
            **os.environ,
            'AGENT_RELAY_HOME': str(self.home),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': '/dev/null',
        }
        # 1) queue-edit insert --requester で依頼主（claude）付き項目を自動採番挿入
        r_ins = _run_cmd(
            [
                str(BIN_DIR / 'agent-relay'), 'demo', 'queue-edit', 'insert', '--top',
                '--requester', 'claude:sess-abcd1234',
                '--requester-label', '画面設計の親',
                '- Q? 公開付きの新機能を追加する',
            ],
            env=env,
        )
        self.assertEqual(r_ins.returncode, 0, r_ins.stderr)
        assigned_q = [l.strip() for l in r_ins.stdout.splitlines() if l.strip().startswith('Q')][-1]
        # 採番された項目が requesters.json に記録されている
        r_rq_show = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'requester', 'show', assigned_q], env=env)
        self.assertEqual(r_rq_show.returncode, 0, r_rq_show.stderr)
        self.assertIn('claude:sess-abcd1234', r_rq_show.stdout)
        self.assertIn('claude --resume sess-abcd1234', r_rq_show.stdout)

        # 2) Q10（要確認）を assigned_q へリンクし、assigned_q が PUBLISH: viewer のみで完了（publish_pending）
        ld10 = self._make_lane(1, 'Q10', 'CONTINUE\nCHECK: 別対処待ち\n', done_text='- Q10 仮完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld10), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld10 / 'finish-state.json')])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'link', str(self.proj), 'Q10', assigned_q])

        ld_new = self._make_lane(2, assigned_q, 'CONTINUE\nPUBLISH: viewer\n', done_text=f'- {assigned_q} 新機能実装完了\n')
        _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld_new), 'continue'])
        _run_cmd([str(BIN_DIR / 'relay-done'), 'record', str(self.proj), str(self.repo), str(ld_new / 'finish-state.json')])

        # Q10 にも後付けで依頼主（codex）を紐づけ
        r_set10 = _run_cmd(
            [str(BIN_DIR / 'agent-relay'), 'demo', 'requester', 'set', 'Q10', 'codex:cx-778899', '--label', '元仕様の相談'],
            env=env,
        )
        self.assertEqual(r_set10.returncode, 0, r_set10.stderr)

        # assigned_q は publish_pending なのでまだ Q10 は連鎖解消されない（公開待ち）
        view1 = dsv.build_view(self.proj)
        self.assertEqual(view1['counts']['publish_pending'], 1)
        self.assertEqual(view1['counts']['provisional'], 1)
        self.assertEqual(view1['counts']['done'], 0)

        # 3) handoff 出力（依頼主ごとの報告文と再開コマンド）
        r_ho = _run_cmd(
            [str(BIN_DIR / 'agent-relay'), 'demo', 'done-status', 'handoff', '--requester', 'claude:sess-abcd1234'],
            env=env,
        )
        self.assertEqual(r_ho.returncode, 0, r_ho.stderr)
        self.assertIn('claude --resume sess-abcd1234', r_ho.stdout)
        self.assertIn(assigned_q, r_ho.stdout)
        self.assertIn('チェック済・公開待ち', r_ho.stdout)

        # ダッシュボード HTML に依頼主別ボックス・公開可能行・コピーボタンが出る
        old_home = dash_build.HOME_DIR
        old_now_home = dash_now.HOME_DIR
        try:
            dash_build.HOME_DIR = str(self.home)
            dash_now.HOME_DIR = str(self.home)
            dash_build.main('demo')
        finally:
            dash_build.HOME_DIR = old_home
            dash_now.HOME_DIR = old_now_home
        html_out = (self.proj / 'dashboard.html').read_text(encoding='utf-8')
        self.assertIn('ds-requesters', html_out)
        self.assertIn('ds-task-row', html_out)
        self.assertIn('ds-copy-btn', html_out)
        self.assertIn('codex resume cx-778899', html_out)

        # 4) resolve-publish で Q13 を公開消化 -> Q13 が完全完了(done)になり、Q10 も連鎖解消で完全完了(done)！
        r_pub = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'done-status', 'resolve-publish', 'viewer', '--note', '公開済'], env=env)
        self.assertEqual(r_pub.returncode, 0, r_pub.stderr)
        self.assertIn('連鎖解消：Q10:C1', r_pub.stdout)
        view2 = dsv.build_view(self.proj)
        self.assertEqual(view2['counts']['provisional'], 0)
        self.assertEqual(view2['counts']['publish_pending'], 0)
        self.assertEqual(view2['counts']['done'], 2)

        # 5) requester remove 動作確認
        r_rm = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'requester', 'remove', 'Q10'], env=env)
        self.assertEqual(r_rm.returncode, 0, r_rm.stderr)
        r_show_miss = _run_cmd([str(BIN_DIR / 'agent-relay'), 'demo', 'requester', 'show', 'Q10'], env=env)
        self.assertNotEqual(r_show_miss.returncode, 0)

    def test_recent_browser_checks_reflects_manual_and_linked_resolution(self):
        ledger = {
            'schema_version': 1,
            'items': {
                'Q20': {
                    'origin': 'finish',
                    'completion_id': 'Q20:1',
                    'finished_at': '2026-12-27 18:00:00',
                    'base_oid': None,
                    'head_oid': None,
                    'commits': [],
                    'summary': 'Q20 画面修正',
                    'next_check_seq': 4,
                    'checks': [
                        {
                            'id': 'C1',
                            'fingerprint': 'fp1',
                            'completion_id': 'Q20:1',
                            'kind': 'manual_check',
                            'source': 'state:CHECK',
                            'hearing_ids': [],
                            'text': 'CHECK: 画面確認',
                            'state': 'resolved',
                            'linked_item': None,
                            'note': 'スクショ6枚を監督が目視して問題なし',
                            'created_at': '2026-12-27 18:00:00',
                            'resolved_at': '2026-12-27 18:10:00',
                            'resolved_by': 'manual',
                            'evidence': {
                                'kind': 'browser_check',
                                'run_id': '20261227T130000Z-11111111',
                                'verdict': 'error',
                                'summary': 'Claude 出力に構造化 JSON が含まれていない',
                                'checked_at': '2026-12-27 18:05:00',
                                'screenshots': ['intents/browser-checks/Q20.C1.20261227T130000Z-11111111-1.png'],
                            },
                        },
                        {
                            'id': 'C2',
                            'fingerprint': 'fp2',
                            'completion_id': 'Q20:1',
                            'kind': 'browser_bug',
                            'source': 'browser_check:C1',
                            'hearing_ids': [],
                            'text': '[不具合] 緑枠が付く',
                            'state': 'resolved',
                            'linked_item': 'Q21',
                            'note': '緑枠を修正',
                            'created_at': '2026-12-27 18:05:00',
                            'resolved_at': '2026-12-27 18:20:00',
                            'resolved_by': 'Q21',
                            'evidence': {
                                'kind': 'browser_check',
                                'run_id': '20261227T130000Z-11111111',
                                'verdict': 'needs_fix',
                                'summary': '不具合あり',
                                'checked_at': '2026-12-27 18:05:00',
                                'screenshots': ['intents/browser-checks/Q20.C1.20261227T130000Z-11111111-1.png'],
                            },
                        },
                    ],
                }
            },
        }
        (self.proj / 'done-status.json').write_text(json.dumps(ledger, ensure_ascii=False), encoding='utf-8')
        view = dsv.build_view(self.proj)
        rec_by_cid = {r['check_id']: r for r in view['recent_browser_checks']}
        # C1: manual 解消 -> 緑バッジ + 手動解消理由 + note 優先
        self.assertEqual(rec_by_cid['C1']['badge_cls'], 'ok')
        self.assertIn('手動確認で解消', rec_by_cid['C1']['badge_label'])
        self.assertEqual(rec_by_cid['C1']['summary'], 'スクショ6枚を監督が目視して問題なし')
        self.assertEqual(len(rec_by_cid['C1']['screenshots']), 1)
        # C2: Q21 で連鎖解消 -> 緑バッジ + Q21 で修正解消 + 重複スクショ省略
        self.assertEqual(rec_by_cid['C2']['badge_cls'], 'ok')
        self.assertEqual(rec_by_cid['C2']['badge_label'], 'Q21 で修正解消')
        self.assertEqual(rec_by_cid['C2']['summary'], '緑枠を修正')
        self.assertEqual(rec_by_cid['C2']['screenshots'], [])

    def test_link_to_done_and_legacy_done_closes_check_and_separates_premise_cause(self):
        (self.proj / 'queue.md').write_text(
            '次の番号：Q20\n\n'
            '## 次にやる\n'
            '- Q10 仮決めあり（公開あり）\n'
            '- Q11 仮決めあり（公開なし）\n'
            '- Q12 完全完了する修正\n'
            '- Q13 仮完了のまま\n'
            '- Q14 公開待ちのまま\n'
            '- Q15 実行中の修正\n'
            '- Q16 Q11に依存する項目\n'
            '\n## 止めたもの（人が見る）\n'
            '- Q17 保留中の項目\n'
            '\n## 済んだもの\n'
            '- Q01 導入前の完了項目\n',
            encoding='utf-8',
        )

        def run(action, *args):
            return _run_cmd([str(BIN_DIR / 'relay-done'), action, str(self.proj), *args])

        def finish_and_record(lane_n, qid, state_text, done_text, dec_text=''):
            ld = self._make_lane(lane_n, qid, state_text, done_text=done_text, dec_text=dec_text)
            r_fin = _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue'])
            self.assertEqual(r_fin.returncode, 0, r_fin.stderr)
            r_rec = run('record', str(self.repo), str(ld / 'finish-state.json'))
            self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
            (ld / 'phase').write_text('reaped\n', encoding='utf-8')

        # Q10: 仮決め2件 + PUBLISH: viewer
        finish_and_record(1, 'Q10', 'CONTINUE\nPUBLISH: viewer\n', '- Q10 完了\n',
                          '- 仮決めA\n- 仮決めB\n')
        # Q11: 仮決め1件（PUBLISHなし）
        finish_and_record(2, 'Q11', 'CONTINUE\n', '- Q11 完了\n', '- 仮決めC\n')
        # Q12: 完全完了（done）
        finish_and_record(3, 'Q12', 'CONTINUE\n', '- Q12 機能を整理して廃止\n')
        # Q13: 仮完了（provisional）
        finish_and_record(4, 'Q13', 'CONTINUE\nCHECK: 確認待ち\n', '- Q13 仮完了\n')
        # Q14: 公開待ち（publish_pending）
        finish_and_record(5, 'Q14', 'CONTINUE\nPUBLISH: viewer\n', '- Q14 公開待ち\n')
        # Q16: Q11 へのリンク元（Q11 が完全完了したら連鎖解消されるか確認）
        finish_and_record(6, 'Q16', 'CONTINUE\nCHECK: Q11待ち\n', '- Q16 完了\n')
        self.assertEqual(run('link', 'Q16', 'Q11').returncode, 0)
        # Q15: 実行中（running）
        ld15 = self.proj / 'lanes' / '7'
        ld15.mkdir(parents=True, exist_ok=True)
        (ld15 / 'item').write_text('Q15\n', encoding='utf-8')
        (ld15 / 'phase').write_text('running\n', encoding='utf-8')

        # 1) --human-answer / --cause なし・不正な原因は完全完了先でも拒否
        self.assertNotEqual(run('link', 'Q10', 'Q12', 'C1').returncode, 0)
        self.assertNotEqual(run('link', 'Q10', 'Q12', 'C1', '--human-answer', '閉じてよい').returncode, 0)
        self.assertNotEqual(run('link', 'Q10', 'Q12', 'C1', '--cause', '前提の機能・決まりが変わった').returncode, 0)
        self.assertNotEqual(run('link', 'Q10', 'Q12', 'C1', '--human-answer', '  ',
                                '--cause', '前提の機能・決まりが変わった').returncode, 0)
        self.assertNotEqual(run('link', 'Q10', 'Q12', 'C1', '--human-answer', '閉じてよい',
                                '--cause', '選択肢にない原因').returncode, 0)
        # resolve --outcome changed は引き続き拒否
        self.assertNotEqual(run('resolve', 'Q10', 'C1', '--human-answer', '変更', '--outcome', 'changed').returncode, 0)

        # 2) 止めたもの（Q17）・不在（Q999）は拒否（直接 resolve 案内なし）
        for bad_q in ('Q17', 'Q999'):
            r_bad = run('link', 'Q10', bad_q, 'C1', '--human-answer', '変更', '--cause', 'その他')
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertNotIn('直接 resolve', r_bad.stderr)

        # 3) 実行中（Q15）・仮完了（Q13）・公開待ち（Q14）への link は従来どおり linked
        for target_q in ('Q15', 'Q13', 'Q14'):
            r_lk = run('link', 'Q10', target_q, 'C2', '--human-answer', '別項目で直す', '--cause', '業務の意味を確かめなかった')
            self.assertEqual(r_lk.returncode, 0, r_lk.stderr)
            _, data, _ = dsv.load_ledger(self.proj)
            c2 = next(c for c in data['items']['Q10']['checks'] if c['id'] == 'C2')
            self.assertEqual(c2['state'], 'linked')
            self.assertEqual(c2['linked_item'], target_q)
            self.assertIsNone(c2['resolved_at'])
            self.assertIsNone(c2['resolved_by'])

        # 4) 完全完了（Q12）へ link（原因：前提の機能・決まりが変わった）→ その場で resolved・resolved_by=linked_done
        r_done = run('link', 'Q10', 'Q12', 'C1', '--human-answer', '機能廃止のため不要',
                     '--cause', '前提の機能・決まりが変わった', '確認メモ')
        self.assertEqual(r_done.returncode, 0, r_done.stderr)
        self.assertIn('Q10 の C1 を Q12（完全完了）に紐づけて閉じた', r_done.stdout)
        _, data, _ = dsv.load_ledger(self.proj)
        c1 = next(c for c in data['items']['Q10']['checks'] if c['id'] == 'C1')
        self.assertEqual(c1['state'], 'resolved')
        self.assertEqual(c1['human_answer'], '機能廃止のため不要')
        self.assertEqual(c1['outcome'], 'changed')
        self.assertEqual(c1['cause'], '前提の機能・決まりが変わった')
        self.assertEqual(c1['linked_item'], 'Q12')
        self.assertEqual(c1['resolved_by'], 'linked_done')
        self.assertTrue(c1['resolved_at'])
        self.assertEqual(c1['note'], '確認メモ')
        # まだ C2 が残っているので Q10 は provisional
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'provisional')
        # すでに閉じた C1 は再 link で上書きできない
        self.assertNotEqual(run('link', 'Q10', 'Q12', 'C1', '--human-answer', '上書き', '--cause', 'その他').returncode, 0)

        # 5) 最後の要確認（C2）も legacy_done（Q01）へ link → Q10 は PUBLISH が残るため publish_pending に切り替わる
        r_leg = run('link', 'Q10', 'Q01', 'C2', '--human-answer', '既存仕様に合わせた', '--cause', '決まっている手本を探さなかった')
        self.assertEqual(r_leg.returncode, 0, r_leg.stderr)
        self.assertIn('Q10 の C2 を Q01（台帳外で済み）に紐づけて閉じた', r_leg.stdout)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'publish_pending')
        c2 = next(c for c in data['items']['Q10']['checks'] if c['id'] == 'C2')
        self.assertEqual(c2['state'], 'resolved')
        self.assertEqual(c2['linked_item'], 'Q01')
        self.assertEqual(c2['resolved_by'], 'linked_done')

        # 6) PUBLISH なしの Q11 で最後の要確認を完全完了（Q12）へ link → Q11 は done になり、Q16 も連鎖解消される
        r_q11 = run('link', 'Q11', 'Q12', 'C1', '--human-answer', '前提変更により不要',
                    '--cause', '前提の機能・決まりが変わった')
        self.assertEqual(r_q11.returncode, 0, r_q11.stderr)
        self.assertIn('Q11 の C1 を Q12（完全完了）に紐づけて閉じた', r_q11.stdout)
        self.assertIn('連鎖解消：Q16:C1', r_q11.stdout)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q11']), 'done')
        self.assertEqual(dsv.derive_status(data['items']['Q16']), 'done')
        self.assertEqual(data['items']['Q11']['checks'][0]['resolved_by'], 'linked_done')
        self.assertEqual(data['items']['Q16']['checks'][0]['resolved_by'], 'Q11')

        # 7) 週別集計（--weekly）：作り手の誤り（changed_author_error / author_error_causes）と前提変更（changed_premise）を分けて数える
        week = next(iter(json.loads(run('list', '--weekly').stdout).values()))
        self.assertEqual(week['kept'], 0)
        self.assertEqual(week['changed'], 3)
        self.assertEqual(week['changed_author_error'], 1)
        self.assertEqual(week['changed_premise'], 2)
        self.assertEqual(week['causes'], {
            '前提の機能・決まりが変わった': 2,
            '決まっている手本を探さなかった': 1,
        })
        self.assertEqual(week['author_error_causes'], {
            '決まっている手本を探さなかった': 1,
        })
        # view のバッジ表示が linked_done を分かりやすく出す
        view = dsv.build_view(self.proj)
        q11_view = next(it for it in view['all_items'] if it['id'] == 'Q11')
        self.assertEqual(q11_view['checks'][0]['badge_label'], '解消済（Q12に紐づけ）')

    def test_not_applicable_and_unverified_outcomes(self):
        (self.proj / 'queue.md').write_text(
            '次の番号：Q25\n\n'
            '## 次にやる\n'
            '- Q10 仮決め複数（公開あり）\n'
            '- Q11 仮決め（公開なし・該当なし）\n'
            '- Q12 仮決め（公開なし・未確認）\n'
            '- Q13 通常確認と未確認の付け直し対象\n'
            '- Q14 Q12に依存する項目\n'
            '- Q15 未完了の修正項目\n'
            '- Q16 完全完了の修正項目\n'
            '- Q17 未確認と該当なしだけの週\n'
            '\n## 済んだもの\n',
            encoding='utf-8',
        )
        clock = self.proj / 'clock'

        def run(action, *args, epoch=None):
            env = None
            if epoch is not None:
                clock.write_text(str(epoch), encoding='utf-8')
                env = {'AGENT_RELAY_CLOCK_FILE': str(clock)}
            return _run_cmd([str(BIN_DIR / 'relay-done'), action, str(self.proj), *args], env=env)

        def finish_and_record(lane_n, qid, state_text, done_text, dec_text=''):
            ld = self._make_lane(lane_n, qid, state_text, done_text=done_text, dec_text=dec_text)
            r_fin = _run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld), 'continue'])
            self.assertEqual(r_fin.returncode, 0, r_fin.stderr)
            r_rec = run('record', str(self.repo), str(ld / 'finish-state.json'))
            self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
            (ld / 'phase').write_text('reaped\n', encoding='utf-8')

        # 2026-12-14 (2026-W51) と 2026-12-21 (2026-W52) の 2 週に分けて検証
        w51 = int(datetime.datetime(2026, 12, 14, 12, 0, 0).timestamp())
        w52 = int(datetime.datetime(2026, 12, 21, 12, 0, 0).timestamp())

        finish_and_record(1, 'Q10', 'CONTINUE\nPUBLISH: viewer\n', '- Q10 完了\n',
                          '- 仮決めA\n- 仮決めB\n- 仮決めC\n')
        finish_and_record(2, 'Q11', 'CONTINUE\n', '- Q11 完了\n', '- 仮決めD\n')
        finish_and_record(3, 'Q12', 'CONTINUE\n', '- Q12 完了\n', '- 仮決めE\n')
        finish_and_record(4, 'Q13', 'CONTINUE\nCHECK: 画面表示を確認\n', '- Q13 完了\n', '- 仮決めF\n- 仮決めG\n')
        finish_and_record(5, 'Q14', 'CONTINUE\nCHECK: Q12完了待ち\n', '- Q14 完了\n')
        finish_and_record(6, 'Q16', 'CONTINUE\n', '- Q16 修正完了\n')
        finish_and_record(7, 'Q17', 'CONTINUE\n', '- Q17 完了\n', '- 仮決めH\n- 仮決めI\n')
        self.assertEqual(run('link', 'Q14', 'Q12').returncode, 0)

        # 1) 必須引数不足・不正組み合わせ・非HUMAN_KINDS・linked状態での拒否
        self.assertNotEqual(run('resolve', 'Q10', 'C1', '--human-answer', '起きない', '--outcome', 'not_applicable').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C1', '--human-answer', '起きない', '--outcome', 'not_applicable', '--reason', '  ').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C1', '--human-answer', '起きない', '--outcome', 'not_applicable',
                                '--reason', '空環境のみ', '--verify-when', '不要').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C2', '--human-answer', 'いったん進める', '--outcome', 'unverified').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C2', '--human-answer', 'いったん進める', '--outcome', 'unverified', '--verify-when', '  ').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C2', '--human-answer', 'いったん進める', '--outcome', 'unverified',
                                '--verify-when', '移行後', '--reason', '不要').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C3', '--human-answer', '認めた', '--outcome', 'kept', '--reason', '不要').returncode, 0)
        # 非 HUMAN_KINDS（Q13 C3 = manual_check）に outcome 等を渡すと拒否
        self.assertNotEqual(run('resolve', 'Q13', 'C3', '--human-answer', '起きない', '--outcome', 'not_applicable', '--reason', '理由').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q13', 'C3', '--human-answer', '進める', '--outcome', 'unverified', '--verify-when', '後で').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q13', 'C3', '--outcome', 'kept').returncode, 0)
        # linked 状態のチェックに not_applicable / unverified は拒否
        self.assertEqual(run('link', 'Q10', 'Q15', 'C3', '--human-answer', '直す', '--cause', 'その他', epoch=w52).returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C3', '--human-answer', '起きない', '--outcome', 'not_applicable', '--reason', '理由').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C3', '--human-answer', '進める', '--outcome', 'unverified', '--verify-when', '後で').returncode, 0)
        self.assertEqual(run('unlink', 'Q10', 'C3').returncode, 0)

        # 2) W51 に not_applicable と unverified のみを記録（分母 0 の週）
        r_na_w51 = run('resolve', 'Q17', 'C1', '--human-answer', '初回移行のみなので起きない',
                       '--outcome', 'not_applicable', '--reason', '空の環境に1回だけ（#12）', epoch=w51)
        self.assertEqual(r_na_w51.returncode, 0, r_na_w51.stderr)
        r_uv_w51 = run('resolve', 'Q17', 'C2', '--human-answer', '自信がないがいったん進める',
                       '--outcome', 'unverified', '--verify-when', '本番移行の結果一覧で確認', epoch=w51)
        self.assertEqual(r_uv_w51.returncode, 0, r_uv_w51.stderr)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q17']), 'done')
        c17_1, c17_2 = data['items']['Q17']['checks']
        self.assertEqual(c17_1['outcome'], 'not_applicable')
        self.assertEqual(c17_1['reason'], '空の環境に1回だけ（#12）')
        self.assertTrue(c17_1['answered_at'])
        self.assertEqual(c17_2['outcome'], 'unverified')
        self.assertEqual(c17_2['verify_when'], '本番移行の結果一覧で確認')

        # 3) W52 に各項目を閉じる（PUBLISH あり → publish_pending、PUBLISH なし → done＋連鎖解消）
        self.assertEqual(run('resolve', 'Q10', 'C1', '--human-answer', '起きない',
                             '--outcome', 'not_applicable', '--reason', '前提上発生しない', epoch=w52).returncode, 0)
        self.assertEqual(run('resolve', 'Q10', 'C2', '--human-answer', 'いったん進める',
                             '--outcome', 'unverified', '--verify-when', '実データ確認時', epoch=w52).returncode, 0)
        self.assertEqual(run('resolve', 'Q10', 'C3', '--human-answer', '仕様どおりでよい',
                             '--outcome', 'kept', epoch=w52).returncode, 0)
        self.assertEqual(run('resolve', 'Q11', 'C1', '--human-answer', '起きないケース',
                             '--outcome', 'not_applicable', '--reason', '対象外フロー', epoch=w52).returncode, 0)
        r_q12 = run('resolve', 'Q12', 'C1', '--human-answer', 'いったんそれでよし',
                    '--outcome', 'unverified', '--verify-when', '移行テスト一覧で確認', epoch=w52)
        self.assertEqual(r_q12.returncode, 0, r_q12.stderr)
        self.assertIn('連鎖解消：Q14:C1', r_q12.stdout)
        self.assertEqual(run('resolve', 'Q13', 'C1', '--human-answer', '未確認で進める',
                             '--outcome', 'unverified', '--verify-when', '結合テスト時', epoch=w52).returncode, 0)
        self.assertEqual(run('resolve', 'Q13', 'C2', '--human-answer', '未確認で進める2',
                             '--outcome', 'unverified', '--verify-when', '受入確認時', epoch=w52).returncode, 0)
        self.assertEqual(run('resolve', 'Q13', 'C3', '画面確認OK').returncode, 0)
        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q10']), 'publish_pending')
        self.assertEqual(dsv.derive_status(data['items']['Q11']), 'done')
        self.assertEqual(dsv.derive_status(data['items']['Q12']), 'done')
        self.assertEqual(dsv.derive_status(data['items']['Q13']), 'done')
        self.assertEqual(dsv.derive_status(data['items']['Q14']), 'done')

        # 4) list --unverified（完全完了の Q17/Q12/Q13 と publish_pending の Q10 の分のみ出る）
        r_unv_json = run('list', '--unverified', '--json')
        self.assertEqual(r_unv_json.returncode, 0, r_unv_json.stderr)
        unv_list = json.loads(r_unv_json.stdout)
        self.assertEqual({(u['item_id'], u['check_id']) for u in unv_list},
                         {('Q17', 'C2'), ('Q10', 'C2'), ('Q12', 'C1'), ('Q13', 'C1'), ('Q13', 'C2')})
        r_unv_txt = run('list', '--unverified')
        self.assertIn('Q17 C2', r_unv_txt.stdout)
        self.assertIn('本番移行の結果一覧で確認', r_unv_txt.stdout)
        self.assertNotIn('Q11 C1', r_unv_txt.stdout)
        # 通常 list にも未確認サマリーが出る
        r_list = run('list')
        self.assertIn('未確認のまま進行：5件', r_list.stdout)

        # 5) show・takeover・ダッシュボード HTML で未確認を解消済と区別して出す
        r_show = run('show', 'Q10')
        self.assertIn('未確認のまま進行（確かめる時期：実データ確認時）', r_show.stdout)
        self.assertIn('該当なし（起きない）', r_show.stdout)
        self.assertIn('起きない理由：前提上発生しない', r_show.stdout)
        r_to = run('takeover', 'Q10')
        self.assertIn('未確認のまま進行（案件全体）：5件', r_to.stdout)
        self.assertIn('未確認のまま進行（確かめる時期：実データ確認時）', r_to.stdout)
        to_json = json.loads(run('takeover', 'Q10', '--json').stdout)
        self.assertEqual(to_json['unverified_count'], 5)
        self.assertEqual(len(to_json['items'][0]['unverified_checks']), 1)
        view = dsv.build_view(self.proj)
        html_out = dsv.html_of(view)
        self.assertIn('class="ds-unverified"', html_out)
        self.assertIn('未確認のまま進行（5件）', html_out)

        # 6) unverified の付け直し：C番号省略は拒否、明示なら kept / not_applicable / unverified / link(changed) 可能＋履歴保持
        self.assertNotEqual(run('resolve', 'Q13', '--human-answer', '確認OK', '--outcome', 'kept', epoch=w52).returncode, 0)
        # Q13 C1: unverified -> unverified（時期更新）-> kept（履歴が 2 件残る）
        self.assertEqual(run('resolve', 'Q13', 'C1', '--human-answer', '時期を延期',
                             '--outcome', 'unverified', '--verify-when', '本番前確認', epoch=w52).returncode, 0)
        self.assertEqual(run('resolve', 'Q13', 'C1', '--human-answer', '実データで確認して認めた',
                             '--outcome', 'kept', epoch=w52).returncode, 0)
        # Q13 C2: unverified -> not_applicable
        self.assertEqual(run('resolve', 'Q13', 'C2', '--human-answer', 'やっぱり起きない',
                             '--outcome', 'not_applicable', '--reason', '対象データなし', epoch=w52).returncode, 0)
        # Q10 C2: unverified -> link to done item Q16 (changed)
        self.assertEqual(run('link', 'Q10', 'Q16', 'C2', '--human-answer', '既存修正に合わせた',
                             '--cause', '業務の意味を確かめなかった', epoch=w52).returncode, 0)
        # Q12 C1: unverified -> link to incomplete Q15 (changed) => Q12 は provisional に戻り、Q14 も逆伝播で linked へ戻る
        r_relink = run('link', 'Q12', 'Q15', 'C1', '--human-answer', '実データで違いが見つかったので直す',
                       '--cause', '業務の意味を確かめなかった', epoch=w52)
        self.assertEqual(r_relink.returncode, 0, r_relink.stderr)
        self.assertIn('逆伝播：Q14:C1', r_relink.stdout)

        _, data, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(data['items']['Q12']), 'provisional')
        self.assertEqual(dsv.derive_status(data['items']['Q14']), 'provisional')
        self.assertEqual(data['items']['Q14']['checks'][0]['state'], 'linked')
        c13_1 = next(c for c in data['items']['Q13']['checks'] if c['id'] == 'C1')
        self.assertEqual(c13_1['outcome'], 'kept')
        self.assertNotIn('verify_when', c13_1)
        self.assertEqual(len(c13_1['answer_history']), 2)
        self.assertEqual(c13_1['answer_history'][0]['outcome'], 'unverified')
        self.assertEqual(c13_1['answer_history'][0]['verify_when'], '結合テスト時')
        self.assertEqual(c13_1['answer_history'][1]['verify_when'], '本番前確認')
        self.assertIn('過去の回答', run('show', 'Q13').stdout)
        c12_1 = data['items']['Q12']['checks'][0]
        self.assertEqual(c12_1['outcome'], 'changed')
        self.assertEqual(c12_1['state'], 'linked')
        self.assertEqual(c12_1['answer_history'][0]['verify_when'], '移行テスト一覧で確認')

        # 7) kept / changed / not_applicable で閉じたチェックは付け直しできない
        self.assertNotEqual(run('resolve', 'Q13', 'C1', '--human-answer', '再変更', '--outcome', 'kept').returncode, 0)
        self.assertNotEqual(run('link', 'Q13', 'Q15', 'C1', '--human-answer', '変更', '--cause', 'その他').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q13', 'C2', '--human-answer', '再変更', '--outcome', 'kept').returncode, 0)
        self.assertNotEqual(run('resolve', 'Q10', 'C2', '--human-answer', '再変更', '--outcome', 'kept').returncode, 0)

        # 8) 週別集計：W51 は分母 0 で percent が None、W52 は kept/changed のみ分母
        weeks = json.loads(run('list', '--weekly').stdout)
        self.assertEqual(weeks['2026-W51']['kept'], 0)
        self.assertEqual(weeks['2026-W51']['changed'], 0)
        self.assertEqual(weeks['2026-W51']['not_applicable'], 1)
        self.assertEqual(weeks['2026-W51']['unverified'], 1)
        self.assertIsNone(weeks['2026-W51']['kept_percent'])
        self.assertIsNone(weeks['2026-W51']['changed_percent'])
        # W52: kept=2 (Q10:C3, Q13:C1), changed=2 (Q10:C2, Q12:C1), not_applicable=3 (Q10:C1, Q11:C1, Q13:C2), unverified=0
        self.assertEqual(weeks['2026-W52']['kept'], 2)
        self.assertEqual(weeks['2026-W52']['changed'], 2)
        self.assertEqual(weeks['2026-W52']['not_applicable'], 3)
        self.assertEqual(weeks['2026-W52']['unverified'], 0)
        self.assertEqual(weeks['2026-W52']['kept_percent'], 50.0)
        self.assertEqual(weeks['2026-W52']['changed_percent'], 50.0)

        # 残る unverified は Q17:C2 のみ
        self.assertEqual([(u['item_id'], u['check_id']) for u in json.loads(run('list', '--unverified', '--json').stdout)],
                         [('Q17', 'C2')])
        # agent-relay CLI ディスパッチ（done-status --unverified）
        r_cli = _run_cmd(
            [str(BIN_DIR / 'agent-relay'), 'demo', 'done-status', '--unverified', '--json'],
            env={'AGENT_RELAY_HOME': str(self.home)},
        )
        self.assertEqual(r_cli.returncode, 0, r_cli.stderr)
        self.assertEqual([(u['item_id'], u['check_id']) for u in json.loads(r_cli.stdout)], [('Q17', 'C2')])

    def test_structured_decision_fields_validation_and_display(self):
        (self.proj / 'queue.md').write_text(
            '次の番号：Q30\n\n'
            '## 次にやる\n'
            '- Q20 欄付き届け出と起きない見込みと未届け\n'
            '- Q21 古い形式の自由文届け出\n'
            '\n## 済んだもの\n',
            encoding='utf-8',
        )

        def run(action, *args):
            return _run_cmd([str(BIN_DIR / 'relay-done'), action, str(self.proj), *args])

        # 1) validate-decisions: 必須 6 欄がそろっていれば通過（値に／を含む長文・複数行・よりどころ：なし）
        dec_f = self.proj / 'tmp_dec.md'
        done_f = self.proj / 'tmp_done.md'
        full_fields = {
            '画面': '管理 → 取り込み → まとめて取り込む（画面なし（API／取り込み）兼用）',
            'きっかけ': '管理者が旧CSVを選んで「取り込む」を押したとき',
            '起きる条件': '上限16時間超えの行に0.01のような小さい人月があるとき。' + '詳細説明' * 25,
            '決めたこと': '四捨五入で0になるときは0.01で入れる',
            '例': '上限40時間、旧0.01 → 0.002 → 0.01（複数パターン：上限24時間、旧0.01 → 0.0033 → 0.01）',
            'ほかの案': '0のまま入れない／誤りにする',
            'よりどころ': 'なし',
            '違ったら直す所': 'ImportBasis.py、R106',
        }

        def build_line(fmap):
            return '- Q20 ' + ' ／ '.join(f'{k}：{v}' for k, v in fmap.items()) + '\n'

        dec_f.write_text(build_line(full_fields), encoding='utf-8')
        done_f.write_text('- Q20 完了\n', encoding='utf-8')
        r_ok = _run_cmd([str(BIN_DIR / 'relay-done'), 'validate-decisions', str(dec_f), '--done', str(done_f)])
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

        # よりどころ：なし（作り手の案）も通る
        f_paren = dict(full_fields, よりどころ='なし（作り手の案）')
        dec_f.write_text(build_line(f_paren), encoding='utf-8')
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'validate-decisions', str(dec_f)]).returncode, 0)

        # 複数行形式でも通る
        dec_f.write_text('\n'.join(f'{k}：{v}' for k, v in full_fields.items()) + '\n', encoding='utf-8')
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-done'), 'validate-decisions', str(dec_f)]).returncode, 0)

        # 必須 6 欄を 1 つずつ欠落・空・「…」「同上」にしたケースすべてを拒否し、不足欄名を返す
        required_labels = ('画面', 'きっかけ', '起きる条件', '決めたこと', '例', 'よりどころ')
        for lbl in required_labels:
            for bad_val in (None, '', '…', '同上'):
                mod = dict(full_fields)
                if bad_val is None:
                    del mod[lbl]
                else:
                    mod[lbl] = bad_val
                dec_f.write_text(build_line(mod), encoding='utf-8')
                r_ng = _run_cmd([str(BIN_DIR / 'relay-done'), 'validate-decisions', str(dec_f)])
                self.assertNotEqual(r_ng.returncode, 0, f'{lbl}={bad_val!r} should fail')
                self.assertIn(lbl, r_ng.stderr)

        # よりどころ以外の欄に「なし」は拒否
        mod_ex_none = dict(full_fields, 例='なし')
        dec_f.write_text(build_line(mod_ex_none), encoding='utf-8')
        r_ex = _run_cmd([str(BIN_DIR / 'relay-done'), 'validate-decisions', str(dec_f)])
        self.assertNotEqual(r_ex.returncode, 0)
        self.assertIn('例', r_ex.stderr)

        # 届け出：なし（計算・権限・データ・業務を見た）だけの区切りは通る
        dec_f.write_text('', encoding='utf-8')
        done_f.write_text('- Q20 完了 届け出：なし（計算・権限・データ・業務を見た）\n', encoding='utf-8')
        self.assertEqual(
            _run_cmd([str(BIN_DIR / 'relay-done'), 'validate-decisions', str(dec_f), '--done', str(done_f)]).returncode,
            0,
        )

        # 2) finish-lane + record：長文（160字超え）・起きない見込み・古い自由文・未届け5欄
        na_fields = {
            '画面': '管理 → 取り込み',
            'きっかけ': '管理者が一括取り込みを実行したとき',
            '起きる条件': '今の前提では起きない：初回移行は空の環境に1回だけ行うため',
            '決めたこと': 'すでに同じ案件がある場合は比較だけにして一覧に出さない',
            '例': '既存案件Aがある状態でCSVにAが含まれる → 更新せず比較ログのみ',
            'よりどころ': '#12',
        }
        ld20 = self._make_lane(
            1, 'Q20', 'CONTINUE\n', done_text='- Q20 完了\n',
            dec_text=build_line(full_fields) + build_line(na_fields),
        )
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld20), 'continue']).returncode, 0)
        # 意図レビュー結果（未届けの業務判断：一部欄が空 → 「差分からは不明」補完）を合成
        fstate_p = ld20 / 'finish-state.json'
        fstate = json.loads(fstate_p.read_text(encoding='utf-8'))
        fstate['done_payload']['intent_review'] = {
            'review_id': 'rev-structured-1',
            'status': 'ok',
            'source': 'intent_file',
            'backend': 'codex',
            'summary': '意図OK',
            'findings': [
                {
                    'id': 'F1',
                    'severity': 'undeclared_decision',
                    'title': '0円の行を非表示にする',
                    'expected': '',
                    'actual': '集計表で0円の行を隠す',
                    'location': 'SummaryView.py',
                    'screen': '集計 → 月別一覧',
                    'trigger': '月別一覧を開いたとき',
                    'condition': '',
                    'decision': '金額が0円の行を一覧から隠す',
                    'example': '',
                }
            ],
        }
        fstate_p.write_text(json.dumps(fstate, ensure_ascii=False), encoding='utf-8')
        r_rec20 = run('record', str(self.repo), str(fstate_p))
        self.assertEqual(r_rec20.returncode, 0, r_rec20.stderr)

        # Q21: 古い自由文 1 行
        ld21 = self._make_lane(2, 'Q21', 'CONTINUE\n', done_text='- Q21 完了\n', dec_text='- Q21 旧形式の自由文による仮決め\n')
        self.assertEqual(_run_cmd([str(BIN_DIR / 'relay-ops'), 'finish-lane', str(self.proj), str(ld21), 'continue']).returncode, 0)
        self.assertEqual(run('record', str(self.repo), str(ld21 / 'finish-state.json')).returncode, 0)

        # 台帳に160字超えの欄が欠損なく保存されていること
        _, ledger, _ = dsv.load_ledger(self.proj)
        c20_1, c20_2, c20_3 = ledger['items']['Q20']['checks']
        self.assertEqual(c20_1['decision_fields']['condition'], full_fields['起きる条件'])
        self.assertGreater(len(c20_1['text']), 160)
        self.assertEqual(c20_1['decision_fields']['alternatives'], '0のまま入れない／誤りにする')
        self.assertEqual(c20_1['decision_fields']['fix_target'], 'ImportBasis.py、R106')
        self.assertEqual(c20_2['state'], 'open')  # 自動クローズされない
        self.assertEqual(c20_3['decision_fields']['screen'], '集計 → 月別一覧')
        self.assertEqual(c20_3['decision_fields']['condition'], '差分からは不明')
        self.assertEqual(c20_3['decision_fields']['example'], '差分からは不明')
        self.assertNotIn('decision_fields', ledger['items']['Q21']['checks'][0])

        # show：欄ごとに分かれて出、[根拠なし]・[起きない見込み]・古い形式も出る
        r_show20 = run('show', 'Q20')
        self.assertIn('[根拠なし]', r_show20.stdout)
        self.assertIn('[起きない見込み]', r_show20.stdout)
        self.assertIn('    画面：管理 → 取り込み → まとめて取り込む', r_show20.stdout)
        self.assertIn('    きっかけ：管理者が旧CSVを選んで「取り込む」を押したとき', r_show20.stdout)
        self.assertIn('    よりどころ：なし', r_show20.stdout)
        self.assertIn('    起きる条件：差分からは不明', r_show20.stdout)
        self.assertIn('旧形式の自由文による仮決め', run('show', 'Q21').stdout)

        # list / takeover：起きない見込みが分かれて出て、欄が1行に詰められない
        r_list = run('list')
        self.assertIn('起きない見込み', r_list.stdout)
        self.assertIn('[根拠なし]', r_list.stdout)
        r_to = run('takeover', 'Q20')
        self.assertIn('- 起きない見込み（人の了承後に `--outcome not_applicable` で閉じる）：', r_to.stdout)
        self.assertIn('    - 画面：管理 → 取り込み → まとめて取り込む', r_to.stdout)
        self.assertIn('[根拠なし]', r_to.stdout)
        self.assertIn('    - 起きる条件：差分からは不明', r_to.stdout)
        self.assertIn('旧形式の自由文による仮決め', run('takeover', 'Q21').stdout)

        # ダッシュボード HTML：欄表示・根拠なし・起きない見込み分離・古い形式すべて描画
        html_out = dsv.html_of(dsv.build_view(self.proj))
        self.assertIn('class="ds-df"', html_out)
        self.assertIn('根拠なし', html_out)
        self.assertIn('起きない見込み（人の了承後に not_applicable で閉じる）', html_out)
        self.assertIn('旧形式の自由文による仮決め', html_out)


if __name__ == '__main__':
    unittest.main()
