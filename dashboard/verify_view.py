"""検証回数・時間・重複候補の表示。集計は bin/verify-dups の aggregate をそのまま使う（読み取り専用・推測値は出さない）。"""
import html
import importlib.machinery
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))

def _load():
    """集計を読み込む（pyc を書かない）。失敗は render 側で固定文言にする。"""
    loader = importlib.machinery.SourceFileLoader('verify_dups', os.path.join(HERE, '..', 'bin', 'verify-dups'))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('verify_dups', loader))
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    return mod


def render(relay_dir):
    """案件フォルダの log/ から検証の節を HTML にする。記録なし・判定不能・0組・重複ありを区別する。"""
    try:
        r = _load().aggregate(f'{relay_dir}/log')
    except Exception:  # 他の表示まで巻き込まない。詳細は画面に出さない
        return '<h2>検証</h2><p><small>検証の集計を読めなかった。回数・時間・重複は表示しない。</small></p>'
    if not r['has_records'] and r['unreadable']:
        return (f'<h2>検証</h2><p><small>読める検証の記録がない（読めない記録 {r["unreadable"]} 件）。'
                '回数・時間・重複は推測せず、表示しない。</small></p>')
    if not r['has_records']:
        return ('<h2>検証</h2><p><small>検証の記録がない（検証コマンドが未設定、または実行履歴なし）。'
                '回数・時間・重複は推測せず、表示しない。</small></p>')
    cards = (f'<div class="c"><b>{r["attempts"]}</b><span>検証の実行回数</span></div>'
             f'<div class="c"><b>{r["seconds"] / 60:.1f}分</b><span>検証の合計時間</span></div>')
    if not r['determinable']:
        dup = ('<div class="c"><b>判定不能</b><span>入力の識別子の記録がなく、重複は数えない'
               f'（{r["indeterminate"]} 回）</span></div>')
        s_dup = '重複 判定不能'
    else:
        dup = (f'<div class="c"><b>{r["duplicate_groups"]}組</b><span>同一条件の重複候補'
               f'（省ける可能性 {r["redundant_runs"]} 回・{r["redundant_seconds"] / 60:.1f}分）</span></div>')
        s_dup = f'重複候補 {r["duplicate_groups"]}組'
        if r['indeterminate']:
            dup += f'<div class="c"><b>{r["indeterminate"]}</b><span>判定不能の回数（重複に含めない）</span></div>'
    summary = html.escape(
        f'実行 {r["attempts"]}回 ／ 合計 {r["seconds"] / 60:.1f}分 ／ {s_dup}（開いて詳細を見る）'
    )
    note = ('重複候補 = 案件・worktree・revision・案件が示した入力の識別子がすべて同じ試行。'
            '再試行も数えるため、省ける回数は上限の目安。')
    if r['unreadable']:
        note += f' 読めない記録 {r["unreadable"]} 件は数えていない。'
    return (f'<h2>検証</h2><details><summary>{summary}</summary>'
            f'<div class="k">{cards}{dup}</div><p><small>{html.escape(note)}</small></p></details>')
