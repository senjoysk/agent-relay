"""relay-efficiency（Q72）の軽量テスト。合成の履歴・検証メタだけ（一時領域。実DB・外部サービス・claude は使わない）。
採否基準: 既知の合成値と一致／旧履歴・欠損・別worktree/cwd/入力は誤検出しない／二重集計しない／
並列で壊れない／新規分だけ読む／生のコマンド・パスを出さない。"""
import importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT/'bin/relay-efficiency')
loader = importlib.machinery.SourceFileLoader('relay_eff', BIN)
eff = importlib.util.module_from_spec(importlib.util.spec_from_loader('relay_eff', loader)); loader.exec_module(eff)
vloader = importlib.machinery.SourceFileLoader('efficiency_view', str(ROOT/'dashboard/efficiency_view.py'))
view = importlib.util.module_from_spec(importlib.util.spec_from_loader('efficiency_view', vloader)); vloader.exec_module(view)

W1, W2 = 'a' * 16, 'b' * 16
A1, A2 = '1' * 16, '2' * 16
C1, C2 = 'c' * 16, 'd' * 16
_n = [0]

def row(item='Q1', t=1000.0, sec=10.0, exit=0, kind='test', wt=W1, argv=A1, cwd=C1, commit='abc1234', dirty=False,
        iid='i1', state=None, schema=2, status='done', **kw):
    _n[0] += 1
    r = dict(id=f'20261222T{_n[0]:06d}Z-{_n[0]:06x}', item=item, status=status, schema=schema, worktree=wt,
             argv_digest=argv, cwd_id=cwd, commit=commit, dirty=dirty, kind=kind, exit=exit, seconds=sec,
             started=t, finished=t + sec, input_state=state or ('match' if iid else 'unset'))
    if iid and (state or 'match') == 'match': r['input_id'] = iid
    r.update(kw)
    if schema == 1:
        for k in ('kind', 'cwd_id', 'input_state', 'input_id'): r.pop(k, None)
    return r

class Eff(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.log = Path(t.name)/'log'; (self.log/'relay-check-history').mkdir(parents=True)

    def hist(self, item, rows, mode='w'):
        with open(self.log/'relay-check-history'/f'{item}.jsonl', mode) as f:
            for r in rows: f.write(json.dumps(r) + '\n')

    def verify(self, sess, n, item='Q1', sec=5.0, exit=1, raw=None):
        d = self.log/sess; d.mkdir(exist_ok=True)
        body = raw if raw is not None else (f'project=p\n' + (f'item={item}\n' if item else '') +
                                            f'lane=1\nworktree=/secret/wt\nrevision=r\nattempt={n}\nexit={exit}\nseconds={sec}\ninput_id=\n')
        (d/f'{n}.meta').write_text(body)

    def summ(self):
        return json.loads((self.log/'efficiency/summary.json').read_text())

    def test_known_synthetic_values(self):
        self.hist('Q1', [
            row(t=1000, sec=10), row(t=1100, sec=12), row(t=1200, sec=14),            # 既知の反復: 3回 → 2回・26秒
            row(t=1300, sec=9, wt=W2), row(t=1400, sec=9, cwd=C2), row(t=1500, sec=9, iid='i2'),
            row(t=1600, sec=9, commit='def5678'), row(t=1700, sec=9, argv=A2),        # 別worktree/cwd/入力/revision/コマンドは別
            row(t=1800, sec=9, iid=None), row(t=1900, sec=9, iid=None),                # 入力ID不明は判定不能
            row(t=1950, sec=9, state='changed', iid='i1'),                              # 前後で変わった: 不明
        ])
        a = self.run_update()
        h = self.summ()['hist']['Q1']
        self.assertEqual((h['runs'], h['judged'], h['unjudged']), (11, 8, 3))
        self.assertEqual((h['repeat_groups'], h['repeat_runs']), (1, 2))
        self.assertAlmostEqual(h['repeat_seconds'], 26.0)
        self.assertEqual((h['bt_candidates'], h['bt_unknown']), (0, 0))

    def run_update(self):
        return eff.update(self.log)

    def test_build_fail_then_test(self):
        self.hist('Q2', [
            row('Q2', t=100, sec=5, kind='build', exit=1, iid=None),
            row('Q2', t=200, sec=30, kind='test', iid=None),                           # 候補: 同worktree・cwd・revision・双方clean
            row('Q2', t=300, sec=7, kind='test', iid=None, dirty=True),                # 片方dirty → 判定不能
            row('Q2', t=400, sec=8, kind='test', iid=None, cwd=C2),                    # 別cwd → 対象外
            row('Q2', t=500, sec=8, kind='test', iid=None, wt=W2),                     # 別worktree → 対象外
            row('Q2', t=600, sec=5, kind='build', exit=0, iid=None),
            row('Q2', t=700, sec=40, kind='test', iid=None),                           # 直前のビルドは成功 → 対象外
            row('Q2', t=800, sec=5, kind='build', exit=2, iid='x'),
            row('Q2', t=900, sec=11, kind='test', iid='x', dirty=True),                # 入力IDが一致なら dirty でも候補
            row('Q2', t=1000, sec=3, kind='build', exit=2, iid=None, commit='aaaa111'),
            row('Q2', t=1100, sec=3, kind='test', iid=None),                           # revision が違う → 判定不能
            row('Q2', t=1200, sec=6, kind='build', exit=1, iid=None), 
            row('Q2', t=1203, sec=6, kind='test', iid=None),                           # ビルドの実行中に重なる(1200+6>1203) → 対象外
            row('Q2', t=1300, sec=5, kind='build', exit=1, iid='x'),
            row('Q2', t=1400, sec=5, kind='test', iid='y'),                            # 双方cleanでも入力IDが違う → 候補にしない
            row('Q2', t=1500, sec=5, kind='build', exit=1, iid=None),
            row('Q2', t=1600, sec=5, kind='test', iid='x', state='changed'),           # 入力が変わったと示された → 判定不能
        ])
        self.run_update()
        h = self.summ()['hist']['Q2']
        self.assertEqual((h['bt_candidates'], h['bt_unknown']), (2, 4))
        self.assertAlmostEqual(h['bt_seconds'], 30 + 11)

    def test_legacy_and_missing_are_indeterminate_not_zero(self):
        self.hist('Q3', [row('Q3', t=1, sec=4, schema=1), row('Q3', t=2, sec=4, schema=1)])   # 旧版: 同じ版でも重複扱いしない
        (self.log/'relay-check-history/Q4.jsonl').write_text('not json\n{"id":"20261222T000000Z-aaaaaa","status":"done"}\n')
        self.run_update()
        s = self.summ()['hist']
        self.assertEqual((s['Q3']['runs'], s['Q3']['legacy'], s['Q3']['judged'], s['Q3']['repeat_runs']), (2, 2, 0, 0))
        self.assertEqual((s['Q4']['runs'], s['Q4']['unreadable']), (0, 2))
        html = view.render(str(self.log.parent))
        self.assertIn('判定不能', html)        # 旧履歴は0件と言わない
        self.assertIn('旧履歴', html)

    def test_verify_whole_retry(self):
        self.verify('verify-L1.aaaa', 1, sec=5, exit=1); self.verify('verify-L1.aaaa', 2, sec=7, exit=0)   # 全体再試行1件・7秒
        self.verify('verify-L2.bbbb', 1, sec=3, exit=0)                                                      # 再試行なし
        self.verify('verify-L1.cccc', 1, item='', sec=2, exit=0)                                              # 項目なし（旧記録）→ ?
        self.verify('verify-L1.dddd', 1, raw='garbage\n')                                                    # 読めない
        os.utime(self.log/'verify-L1.dddd/1.meta', (1, 1))                                                  # 古い（書きかけではない）
        self.run_update()
        v = self.summ()['verify']
        self.assertEqual((v['Q1']['attempts'], v['Q1']['retries']), (3, 1)); self.assertAlmostEqual(v['Q1']['retry_seconds'], 7)
        self.assertEqual((v['?']['attempts'], v['?']['unreadable'], v['?']['no_item']), (1, 1, 1))

    def test_idempotent_and_incremental(self):
        self.hist('Q1', [row(t=1, sec=3), row(t=2, sec=4)]); self.hist('Q2', [row('Q2', t=1)]); self.hist('Q3', [row('Q3', t=1)])
        self.verify('verify-L1.aaaa', 1); self.verify('verify-L1.aaaa', 2)
        a = self.run_update(); self.assertEqual((a['hist_read'], a['verify_new']), (3, 2))
        first = self.summ(); first.pop('updated')
        b = self.run_update(); self.assertEqual((b['hist_read'], b['hist_cached'], b['verify_new'], b['verify_cached']), (0, 3, 0, 2))
        second = self.summ(); second.pop('updated'); self.assertEqual(first, second)   # 二重集計なし
        self.hist('Q1', [row(t=3, sec=5)], 'a'); self.verify('verify-L1.eeee', 1, item='Q9')
        c = self.run_update(); self.assertEqual((c['hist_read'], c['hist_cached'], c['verify_new']), (1, 2, 1))   # 変わった項目と新規の1試行だけ
        self.assertEqual(self.summ()['hist']['Q1']['runs'], 3)
        # 同じIDの行が再度追記されても数えない
        dup = json.loads((self.log/'relay-check-history/Q1.jsonl').read_text().splitlines()[0])
        self.hist('Q1', [dup], 'a'); self.run_update(); self.assertEqual(self.summ()['hist']['Q1']['runs'], 3)

    def test_parallel_updates_are_safe(self):
        self.hist('Q1', [row(t=i, sec=2) for i in range(30)]); self.verify('verify-L1.aaaa', 1); self.verify('verify-L1.aaaa', 2)
        ps = [subprocess.Popen([sys.executable, '-I', BIN, 'update', str(self.log)], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(6)]
        codes = [p.wait() for p in ps]
        for p in ps: p.stdout.close(); p.stderr.close()
        self.assertEqual(codes, [0] * 6)
        par = self.summ(); par.pop('updated')
        self.assertEqual((par['hist']['Q1']['runs'], par['verify']['Q1']['attempts'], par['verify']['Q1']['retries']), (30, 2, 1))
        self.assertEqual(sorted(os.listdir(self.log/'efficiency')), ['lock', 'summary.json'])   # 一時ファイルが残らない
        self.assertEqual(oct((self.log/'efficiency/summary.json').stat().st_mode & 0o777), '0o600')

    def test_no_raw_values_and_view_states(self):
        self.assertIn('集計がない', view.render(str(self.log.parent)))          # 集計ファイル自体がない
        eff.update(self.log)
        self.assertIn('記録なし', view.render(str(self.log.parent)))            # 集計はあるが記録がない（0件とは別）
        self.hist('Q1', [row(t=1, sec=3), row(t=2, sec=4)]); self.verify('verify-L1.aaaa', 1); self.verify('verify-L1.aaaa', 2)
        eff.update(self.log)
        text = (self.log/'efficiency/summary.json').read_text()
        for secret in (W1, A1, C1, 'abc1234', 'i1', '/secret/wt'): self.assertNotIn(secret, text)
        html = view.render(str(self.log.parent))
        self.assertIn('<details><summary>', html)                                # 既定は折りたたむ（open なし）
        self.assertNotIn('<details open', html)
        self.assertIn('</details>', html)
        self.assertIn('全1項目', html)
        self.assertIn('1件 / 5.0秒', html)                                       # 全体再試行（2回目は5秒）
        self.assertIn('1件 / 4.0秒', html)                                       # 反復（2回目の4秒。節約ではない）
        self.assertIn('節約は未測定', html)
        for secret in (W1, A1, C1, '/secret/wt'): self.assertNotIn(secret, html)

    def test_view_totals_keep_indeterminate(self):
        self.hist('Q5', [row('Q5', t=1, iid=None, kind='other'), row('Q5', t=2, iid=None, kind='other')])   # 種別不明・入力ID不明
        (self.log/'relay-check-history/Q6.jsonl').write_text('broken\n')
        eff.update(self.log)
        html = view.render(str(self.log.parent))
        self.assertNotIn('2件 / 0.0秒', html)
        tot = html.split('全2項目の合計')[1]
        self.assertIn('判定不能', tot)                 # 合計の反復・ビルド後テストは0件ではなく判定不能
        self.assertIn('検証なし', tot)                 # 検証の記録がなければ0件ではない
        self.assertIn('読めない記録 1件', html)
        self.assertNotIn('0件 / 0.0秒</th><th>0件', tot)

    def test_unfinished_meta_not_marked_seen(self):
        self.verify('verify-L1.aaaa', 1, raw='')       # 書きかけ（空・直近）
        a = self.run_update(); self.assertEqual(a['verify_new'], 0)
        self.verify('verify-L1.aaaa', 1); b = self.run_update(); self.assertEqual(b['verify_new'], 1)
        self.assertEqual(self.summ()['verify']['Q1']['attempts'], 1)

    def test_corrupt_state_and_symlink_refused(self):
        self.hist('Q1', [row(t=1)])
        (self.log/'efficiency').mkdir(); (self.log/'efficiency/summary.json').write_text('{broken')
        self.run_update(); self.assertEqual(self.summ()['hist']['Q1']['runs'], 1)
        (self.log/'efficiency/summary.json').write_text(json.dumps(dict(schema=99)))
        self.run_update(); self.assertEqual(self.summ()['schema'], 1)
        os.rename(self.log/'efficiency', self.log/'efficiency.real'); os.symlink(self.log/'efficiency.real', self.log/'efficiency')
        with self.assertRaises(SystemExit): eff.update(self.log)
        self.assertIsNone(eff.update(self.log/'nope'))

    def work(self, lane, item, rows, running=0):
        d = self.log.parent/'lanes'/str(lane); (d/'work/relay-check').mkdir(parents=True, exist_ok=True)
        (d/'relay_item').write_text(item + '\n')
        for i, r in enumerate(rows):
            m = {k: v for k, v in r.items() if k not in ('item', 'schema')}
            if i >= len(rows) - running: m['status'] = 'running'
            m['command'] = 'secret-command'
            (d/'work/relay-check'/r['id']).mkdir(exist_ok=True)
            (d/'work/relay-check'/r['id']/'meta.json').write_text(json.dumps(m))
        return d

    def test_unsaved_latest_item_is_read_from_lane_work(self):
        saved = [row('Q7', t=1000, sec=10)]
        fresh = [row('Q7', t=1100, sec=12), row('Q7', t=1200, sec=14)]
        self.hist('Q7', saved)
        self.work(1, 'Q7', saved + fresh)                                          # 保存済みと重なる1回は二重に数えない
        self.work(2, 'Q8', [row('Q8', sec=3), row('Q8', sec=3)], running=1)        # 履歴のない項目も出る。実行中は数えない
        self.run_update()
        s = self.summ()['hist']
        self.assertEqual((s['Q7']['runs'], s['Q7']['repeat_runs'], s['Q8']['runs']), (3, 2, 1))
        self.assertAlmostEqual(s['Q7']['seconds'], 36.0)
        self.assertNotIn('secret-command', (self.log/'efficiency/summary.json').read_text())
        self.assertEqual(os.listdir(self.log/'relay-check-history'), ['Q7.jsonl'])  # 履歴は書き換えない
        self.assertEqual(len((self.log/'relay-check-history/Q7.jsonl').read_text().splitlines()), 1)
        b = self.run_update(); self.assertEqual((b['hist_read'], b['hist_cached']), (0, 2))
        self.work(1, 'Q7', fresh + [row('Q7', t=1300, sec=1)])                     # work の増加は次の更新で反映
        c = self.run_update(); self.assertEqual((c['hist_read'], self.summ()['hist']['Q7']['runs']), (1, 4))

    def test_saved_then_cleared_work_gives_same_result(self):
        rows = [row('Q7', t=1000), row('Q7', t=1100)]
        d = self.work(1, 'Q7', rows); self.run_update()
        before = self.summ()['hist']['Q7']; before.pop('sig')
        r = subprocess.run([sys.executable, '-I', str(ROOT/'bin/relay-check'), 'archive', 'Q7', str(self.log/'relay-check-history')],
                           env=dict(os.environ, RELAY_TMP=str(d/'work')))
        self.assertEqual(r.returncode, 0)
        os.rename(d/'work', d/'work.old'); self.run_update()
        after = self.summ()['hist']['Q7']; after.pop('sig')
        self.assertEqual(before, after)

    def test_lane_work_without_item_or_symlink_is_ignored(self):
        a = self.work(1, '../x', [row()]); b = self.work(2, 'Q1', [row()])
        os.rename(b/'work', b/'real'); os.symlink(b/'real', b/'work')
        self.run_update()
        self.assertEqual(self.summ()['hist'], {})
        self.assertTrue(a.is_dir())

    def test_cost_cached_run_reads_no_history(self):
        for i in range(150): self.hist(f'Q{i}', [row(f'Q{i}', t=j, sec=1) for j in range(60)])
        t0 = time.monotonic(); a = self.run_update(); t1 = time.monotonic(); b = self.run_update(); t2 = time.monotonic()
        self.assertEqual((a['hist_read'], b['hist_read'], b['hist_cached']), (150, 0, 150))
        print(f'  [測定] 150項目×60行 初回{t1-t0:.2f}秒・2回目{t2-t1:.2f}秒（履歴を読まない）')
        self.assertLess(t2 - t1, 2.0)

if __name__ == '__main__':
    unittest.main()
