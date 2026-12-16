"""案件の時間と費用を数える。

- ループ：<案件>/log/*.jsonl の result 行（実額）
- 対話の会話：~/.claude/projects/<dir>/**/*.jsonl のトークン数に、ループの記録から推定した単価を当てる（±15% ほど）。
  ループの会話（session_id がループのログにあるもの）は除く。
- 対話の稼働時間：記録の時刻を並べ、5分以内の間だけをつなげた長さ（会話を並べて開いても重ねて数えない）
"""
import collections
import datetime as dt
import glob
import json
import os

GAP_SEC = 300
# 単価の比（入力を1とする）：キャッシュ書き込み（1時間）2・キャッシュ読み 0.1・出力 5
RATIO = (1, 2, 0.1, 5)


def _lines(path):
    with open(path) as f:
        for line in f:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def estimate(relay_dir, claude_dirs):
    relay_sessions = set()
    samples = collections.defaultdict(list)
    for f in glob.glob(f'{relay_dir}/log/*.jsonl'):
        for d in _lines(f):
            if d.get('session_id'):
                relay_sessions.add(d['session_id'])
            if d.get('type') == 'result':
                for m, u in (d.get('modelUsage') or {}).items():
                    v = (u.get('inputTokens', 0), u.get('cacheCreationInputTokens', 0),
                         u.get('cacheReadInputTokens', 0), u.get('outputTokens', 0))
                    samples[m].append((sum(a * b for a, b in zip(v, RATIO)), u.get('costUSD', 0)))
    # モデルごとの入力の単価（最小二乗）
    price = {m: sum(w * c for w, c in s) / sum(w * w for w, c in s) for m, s in samples.items() if any(w for w, _ in s)}

    def price_of(model):
        if model in price:
            return price[model]
        fam = model.split('-')[1] if model.count('-') >= 1 else None
        return next((p for m, p in price.items() if fam and fam in m), None)

    seen, stamps = set(), []
    tokens = collections.defaultdict(lambda: [0, 0, 0, 0])
    usd_by_day = collections.defaultdict(float)
    for cdir in claude_dirs:
        for f in glob.glob(os.path.expanduser(f'~/.claude/projects/{cdir}/**/*.jsonl'), recursive=True):
            for d in _lines(f):
                if d.get('sessionId') in relay_sessions:
                    continue
                if d.get('timestamp') and d.get('type') in ('user', 'assistant'):
                    stamps.append(d['timestamp'])
                msg = d.get('message') or {}
                u, mid = msg.get('usage'), msg.get('id')
                if not u or not mid or mid in seen:
                    continue
                seen.add(mid)
                model = msg.get('model', '?')
                v = (u.get('input_tokens', 0), u.get('cache_creation_input_tokens', 0),
                     u.get('cache_read_input_tokens', 0), u.get('output_tokens', 0))
                tokens[model] = [a + b for a, b in zip(tokens[model], v)]
                p = price_of(model)
                if p:
                    usd_by_day[d.get('timestamp', '')[:10]] += p * sum(a * b for a, b in zip(v, RATIO))

    unpriced = {m: sum(v) for m, v in tokens.items() if not price_of(m) and sum(v)}
    active = collections.defaultdict(float)
    prev = None
    for t in sorted(dt.datetime.fromisoformat(s.replace('Z', '+00:00')) for s in stamps):
        if prev and (t - prev).total_seconds() <= GAP_SEC:
            active[(t + dt.timedelta(hours=9)).strftime('%Y-%m-%d')] += (t - prev).total_seconds() / 60
        prev = t
    return {
        'usd': sum(usd_by_day.values()),
        'usd_by_day': dict(usd_by_day),
        'active_min': round(sum(active.values())),
        'active_by_day': {k: round(v) for k, v in active.items()},
        'unpriced_tokens': unpriced,
    }


if __name__ == '__main__':
    import sys
    home_dir = os.environ.get('AGENT_RELAY_HOME', os.path.expanduser('~/.agent-relay'))
    r = estimate(f'{home_dir}/{sys.argv[1]}', sys.argv[2:])
    print(json.dumps(r, ensure_ascii=False, indent=1))
