#!/usr/bin/env python3
"""ダッシュボード「ループの区切りごと」と放置ループ KPI の30秒同期のテスト（合成データ）。

python3 tests/test_loop_usage_sync.py で流す。node が要る（renderNow() を模擬 DOM で実行する）。
"""
import html as htmllib
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tests"))
import loop_usage  # noqa: E402
import test_queue_edit_dashboard as base  # noqa: E402

HEADER = "開始\t項目\tモデル\t分\t費用(USD)\t入力\t出力\tターン\t結果\n"
N_DONE = 36  # 全文を付ける直近30件を超える数


def usage_row(i, qid, minutes=5, usd="0.50"):
    return f"12/20 {10 + i // 60:02d}:{i % 60:02d}\t{qid}\tsonnet\t{minutes}\t{usd}\t3\t100\t50\tdone\n"


def run_py(env, script, name="proj"):
    r = subprocess.run(["python3", str(ROOT / "dashboard" / script), name], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def read_now(proj):
    t = (proj / "dashboard-now.js").read_text(encoding="utf-8")
    return json.loads(t[len("window.RELAY_NOW = "):].rstrip(";\n"))


class LoopUsageSyncTest(unittest.TestCase):
    def _prepare(self, td):
        proj, env = base.QueueEditDashboardTest()._setup(
            td, dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}))
        done = [f"- Q{i:02d} 済んだ作業{i}（詳細メモ）" for i in range(N_DONE, 0, -1)]
        (proj / "queue.md").write_text(
            "次の番号：Q50\n\n## 次にやる\n- Q40 いま走っている作業\n\n## 済んだもの\n" + "\n".join(done) + "\n",
            encoding="utf-8")
        rows = "".join(usage_row(i, f"Q{i:02d}") for i in range(1, N_DONE + 1))
        (proj / "usage.tsv").write_text(HEADER + rows, encoding="utf-8")
        lane = proj / "lanes" / "1"
        lane.mkdir(parents=True)
        (lane / "item").write_text("Q40\n", encoding="utf-8")
        (lane / "line").write_text("- Q40 いま走っている作業\n", encoding="utf-8")
        return proj, env

    def _finish_q40(self, proj, env):
        """Q40 が終わる：レーンが空き、済んだもの先頭へ移り、usage.tsv に1行足される。HTML は作り直さない"""
        done = [f"- Q{i:02d} 済んだ作業{i}（詳細メモ）" for i in range(N_DONE, 0, -1)]
        (proj / "queue.md").write_text(
            "次の番号：Q50\n\n## 次にやる\n\n## 済んだもの\n- Q40 いま走っていた作業（abc1234）\n" + "\n".join(done) + "\n",
            encoding="utf-8")
        with open(proj / "usage.tsv", "a", encoding="utf-8") as f:
            f.write(usage_row(50, "Q40", minutes=7, usd="1.25"))
        (proj / "lanes" / "1" / "item").write_text("", encoding="utf-8")
        (proj / "lanes" / "1" / "line").write_text("", encoding="utf-8")
        run_py(env, "now.py")

    def test_shared_summary_matches_build_and_now(self):
        """build.py と now.py が同じ集計（loop_usage）を使い、既知の合成データと一致する"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._prepare(td)
            run_py(env, "now.py")
            lu = read_now(proj)["loop_usage"]
            runs, usd, minutes, by_item = loop_usage.summary(str(proj))
            self.assertEqual(runs, N_DONE)
            self.assertAlmostEqual(usd, 0.5 * N_DONE)
            self.assertEqual((lu["runs"], lu["minutes"]), (runs, minutes))
            self.assertAlmostEqual(lu["usd"], usd)
            self.assertEqual([i["id"] for i in lu["items"]], list(by_item))
            self.assertEqual(lu["items"][0]["id"], f"Q{N_DONE:02d}")  # 最後に回した順
            # 直近30件だけ全文つき
            self.assertTrue(all("full" in i for i in lu["items"][:30]))
            self.assertTrue(all("full" not in i for i in lu["items"][30:]))

    def test_advice_cost_is_in_totals_but_not_in_runs(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._prepare(pathlib.Path(td))
            before = loop_usage.summary(str(proj))
            self.assertEqual(loop_usage.advice_text(str(proj)), "")
            folder = proj / "log" / "queue-advice"
            folder.mkdir(parents=True)
            (folder / "calls.jsonl").write_text('{"cost": 1.25}\n{"cost": null}\n壊れた行\n{"cost": 2}\n', encoding="utf-8")
            after = loop_usage.summary(str(proj))
            self.assertAlmostEqual(after[1], before[1] + 3.25)
            self.assertEqual((after[0], after[2], after[3]), (before[0], before[2], before[3]))
            text = "うち queue の提案 $3.25・3回（1回は費用不明）"
            run_py(env, "build.py")
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn(f'<b>${int(after[1] + 0.5)}</b><span>放置ループ（実額）<span id="kpi-advice-usd" style="display:block">{text}</span>', html_text)
            run_py(env, "now.py")
            lu = read_now(proj)["loop_usage"]
            self.assertEqual((lu["advice"], lu["usd"]), (text, round(after[1], 4)))
            r = subprocess.run([str(ROOT / "bin" / "agent-relay"), "proj", "usage"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.splitlines()[-1], f"費用の合計 ${after[1]:.2f}（{text}）")

    def test_item_leaving_now_enters_list_head_with_modal_fold_and_kpi(self):
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._prepare(td)
            run_py(env, "build.py")
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            run_py(env, "now.py")
            before = read_now(proj)
            self.assertEqual(before["lanes"][0]["item"], "Q40")
            self.assertNotIn("Q40", [i["id"] for i in before["loop_usage"]["items"]])

            self._finish_q40(proj, env)
            after = read_now(proj)
            after["loop_usage"]["advice"] = "うち queue の提案 $0.77・1回"
            self.assertEqual(after["lanes"][0]["item"], "")
            lu = after["loop_usage"]
            self.assertEqual(lu["runs"], N_DONE + 1)
            self.assertAlmostEqual(lu["usd"], 0.5 * N_DONE + 1.25)
            self.assertEqual(lu["items"][0], {"id": "Q40", "usd": 1.25, "full": "Q40 いま走っていた作業（abc1234）"})

            sec = html_text.split('id="loop-usage-list"', 1)[1].split("<h2>いま</h2>", 1)[0]
            initial_qids = [{"id": a, "full": htmllib.unescape(b)}
                            for b, a in re.findall(r'class="qid" data-full="([^"]*)">([^<]*)</a>', html_text)]
            sig = htmllib.unescape(re.search(r'id="loop-usage-list" data-sig="([^"]*)"', html_text).group(1))
            talk = re.search(r'data-talk-usd="([^"]*)"', html_text).group(1)
            n_hidden0 = sec.count("data-fold")
            script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)
            runner = td / "run_loop_usage.js"
            runner.write_text(f"""
const mkKpi = () => {{ const b = {{ textContent: '' }}; return {{ b, querySelector: (s) => (s === 'b' ? b : null), dataset: {{}} }}; }};
const kMin = mkKpi(), kUsd = mkKpi(), kTotal = mkKpi(); kTotal.dataset.talkUsd = '{talk}';
const kRuns = {{ textContent: '' }}, kAdv = {{ textContent: '' }};
let rows = Array.from({{ length: {n_hidden0} }}, () => ({{ hidden: false }})); // 人が「前のN件も出す」を押して開いた状態
const btn = {{ textContent: '前の行を閉じる' }};
let sets = 0, inner = '';
const list = {{
  dataset: {{ sig: {json.dumps(sig)} }},
  get innerHTML() {{ return inner; }},
  set innerHTML(v) {{ inner = v; sets++; btn.textContent = '前の1件も出す'; rows = Array.from({{ length: (v.match(/data-fold/g) || []).length }}, () => ({{ hidden: true }})); }},
  querySelectorAll: (s) => (s === '[data-fold]' ? rows : []),
  querySelector: (s) => (s === 'button.more' ? btn : null),
}};
const byId = {{ 'loop-usage-list': list, 'kpi-loop-min': kMin, 'kpi-loop-usd': kUsd, 'kpi-total-usd': kTotal, 'kpi-loop-runs': kRuns, 'kpi-advice-usd': kAdv }};
const nowEls = [{{ dataset: {{ next: '1' }}, innerHTML: '' }}];
const initial = {json.dumps(initial_qids, ensure_ascii=False)}.map(q => ({{ textContent: q.id, dataset: {{ full: q.full }} }}));
const before = {json.dumps(before, ensure_ascii=False)};
const data = {json.dumps(after, ensure_ascii=False)};
global.window = {{ RELAY_NOW: before }};
global.document = {{
  querySelectorAll: (s) => (s === '.now' ? nowEls : s === '.qid[data-full]' ? initial : []),
  getElementById: (id) => byId[id] || null,
  createElement: () => ({{ className: '', textContent: '', hidden: false, remove() {{}} }}),
  addEventListener: () => {{}},
  body: {{ appendChild: () => {{}} }},
}};
global.setInterval = () => {{}};
{script}
renderNow(); // 完了前のデータ：build.py が埋めた data-sig と一致するので作り直さない
const setsBefore = sets;
window.RELAY_NOW = data;
renderNow();
const first = {{ inner, sets, hiddenRows: rows.filter(r => r.hidden).length, nRows: rows.length, btn: btn.textContent,
  kMin: kMin.b.textContent, kUsd: kUsd.b.textContent, kTotal: kTotal.b.textContent, runs: kRuns.textContent, adv: kAdv.textContent }};
renderNow(); // 同じデータをもう一度：DOM を作り直さない
const second = {{ sets }};
// 旧 dashboard-now.js（loop_usage なし）：何も触らない
delete data.loop_usage; list.dataset.sig = 'x'; renderNow();
console.log(JSON.stringify({{ setsBefore, first, second, legacySets: sets }}));
""", encoding="utf-8")
            r = subprocess.run(["node", str(runner)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual(out["setsBefore"], 0)
            f = out["first"]
            # 先頭に Q40（元は「いま」にいた）。モーダルの全文つき
            self.assertTrue(f["inner"].startswith(
                '<div class="b"><span class="l"><a href="#" class="qid" data-full="Q40 いま走っていた作業（abc1234）">Q40</a></span>'), f["inner"][:300])
            self.assertIn('<span class="v">$1.25</span>', f["inner"])
            # 全文を持たない古い行（31件目より後ろ）も、初期 DOM の全文を保つ
            self.assertIn('<a href="#" class="qid" data-full="Q01 済んだ作業1（詳細メモ）">Q01</a>', f["inner"])
            # 折り畳み：37件のうち15件を出し、開いていた状態を保つ
            self.assertEqual(f["nRows"], N_DONE + 1 - 15)
            self.assertEqual(f["hiddenRows"], 0)
            self.assertEqual(f["btn"], "前の行を閉じる")
            self.assertIn(f'前の{N_DONE + 1 - 15}件も出す', f["inner"])
            # KPI
            self.assertEqual(f["runs"], str(N_DONE + 1))
            self.assertEqual(f["adv"], "うち queue の提案 $0.77・1回")
            # 開始は1分刻みで各5分なので重なりは1回だけ数える：10:01〜10:41 の40分 + Q40 の7分 = 47分
            self.assertEqual(f["kMin"], "0時間47分")
            self.assertEqual(f["kUsd"], f"${0.5 * N_DONE + 1.25:.0f}")
            self.assertEqual(f["kTotal"], f"≈${0.5 * N_DONE + 1.25 + float(talk):.0f}")
            self.assertEqual(f["sets"], 1)
            self.assertEqual(out["second"]["sets"], 1)
            self.assertEqual(out["legacySets"], 1)

    def test_no_usage_file_gives_empty_summary(self):
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._prepare(td)
            (proj / "usage.tsv").write_text("", encoding="utf-8")
            run_py(env, "now.py")
            lu = read_now(proj)["loop_usage"]
            self.assertEqual((lu["runs"], lu["usd"], lu["minutes"], lu["items"]), (0, 0, 0, []))


if __name__ == "__main__":
    unittest.main()
