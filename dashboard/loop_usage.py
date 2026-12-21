"""放置ループの集計（usage.tsv）。build.py と now.py の単一ソース。会話の記録は読まない軽い処理。

usage.tsv は区切りを終えるたびに1行足される：開始・項目・モデル・分・費用(USD)・…（9列以上）。使うのは 0・1・3・4 列。
"""
import datetime
import os
import re


def read_rows(relay_dir):
    p = f'{relay_dir}/usage.tsv'
    # 区切りの行だけ（レビューを呼ばなかった印「。⚠ …」はタブのない行で足される）
    if not os.path.exists(p):
        return []
    with open(p, encoding='utf-8', errors='replace') as f:
        raw_lines = f.read().splitlines()[1:]
    return [r for r in (l.split('\t') for l in raw_lines) if len(r) >= 9]


def by_item_of(rows):
    by_item = {}
    for r in rows:
        by_item[r[1]] = by_item.get(r[1], 0) + float(r[4])
    # 最後に回した順（usage.tsv は足した順なので、行の位置で新しさが分かる。開始の列は年がない）
    last = {r[1]: i for i, r in enumerate(rows)}
    return dict(sorted(by_item.items(), key=lambda x: -last[x[0]]))


def busy_minutes(rows, today=None):
    """区切りの [開始, 開始+分] を並べ、重なりを1回だけ数えた長さ（分）。2本で回すと区切りの分の和は長く出る。
    開始は「12/13 21:45」で年がない。行は終えた順に足されるので、月が大きく戻ったら年が変わったと見て、
    最後の行を今日から見た直近のその月日の年に置き、さかのぼって年を当てる（2/29 があるので本当の年にする）"""
    parsed, k, prev_month = [], 0, None
    for r in rows:
        m = re.match(r'(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2})$', r[0].strip())
        if not m or not r[3].strip().isdigit():
            continue
        mo, d, h, mi = map(int, m.groups())
        if prev_month is not None and mo < prev_month - 6:
            k += 1
        prev_month = mo
        parsed.append((k, mo, d, h, mi, int(r[3])))
    if not parsed:
        return 0
    today = today or datetime.date.today()
    last = parsed[-1]
    last_year = today.year if (last[1], last[2]) <= (today.month, today.day) else today.year - 1
    spans = []
    for k, mo, d, h, mi, mins in parsed:
        try:
            t = datetime.datetime(last_year - (parsed[-1][0] - k), mo, d, h, mi)
        except ValueError:
            continue
        spans.append((t, t + datetime.timedelta(minutes=mins)))
    total, end = 0, None
    for a, b in sorted(spans):
        if end is None or a > end:
            total += (b - a).total_seconds()
            end = b
        elif b > end:
            total += (b - end).total_seconds()
            end = b
    return int(total // 60)


def summary(relay_dir, today=None):
    """(回数, 実額USD, 放置ループの分, {項目: USD}（最後に回した順）)"""
    rows = read_rows(relay_dir)
    return len(rows), sum(float(r[4]) for r in rows), busy_minutes(rows, today), by_item_of(rows)
