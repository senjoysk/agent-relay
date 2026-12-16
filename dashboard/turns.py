#!/usr/bin/env python3
"""区切りの会話ログ（stream-json）から、時間の内訳と道具の呼び出し回数を種類別に出す。

使い方：
  python3 dashboard/turns.py [--json | --read-count] <log.jsonl ...>
"""
import collections
import datetime
import json
import pathlib
import re
import sys

CATEGORIES = ("読む", "書く", "ビルド", "テスト", "git", "裏エージェント", "その他")

_HEREDOC_START_RE = re.compile(r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))")
_ENV_PREFIX_RE = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|\'[^\']*\'|\S*)\s+)+')
_SEG_SPLIT_RE = re.compile(r"(?:&&|\|\||;|\||\n)")

_TEST_SEG_RE = re.compile(
    r"^(?:"
    r"dotnet\s+test\b"
    r"|pytest\b"
    r"|python3?\s+-m\s+(?:unittest|pytest)\b"
    r"|python3?\s+\S*test_[A-Za-z0-9_]+\.py\b"
    r"|npm\s+(?:run\s+)?test\b"
    r"|npx\s+(?:vitest|playwright|jest)\b"
    r"|(?:vitest|jest|playwright)\b"
    r"|cargo\s+test\b"
    r"|go\s+test\b"
    r")"
)
_BUILD_SEG_RE = re.compile(
    r"^(?:"
    r"dotnet\s+(?:build|restore|ef)\b"
    r"|npm\s+(?:run\s+)?(?:build|typecheck|lint|ci)\b"
    r"|npx\s+(?:tsc|vite|eslint)\b"
    r"|tsc\b"
    r"|vite\s+build\b"
    r"|cargo\s+(?:build|check)\b"
    r"|go\s+build\b"
    r"|make\b"
    r")"
)
_GIT_SEG_RE = re.compile(r"^git\b")
_WRITE_SEG_RE = re.compile(r"^(?:sed\s+-i\b|tee\b|mkdir\b|cp\b|mv\b|rm\b|trash\b|touch\b|chmod\b)")
_READ_SEG_RE = re.compile(
    r"^(?:"
    r"cat\b|head\b|tail\b|sed\b|grep\b|egrep\b|fgrep\b|rg\b|ag\b|find\b|ls\b|wc\b"
    r"|awk\b|cut\b|sort\b|uniq\b|less\b|file\b|stat\b|readlink\b|pwd\b|which\b|xargs\b"
    r"|echo\s+[\"']=="
    r")"
)
_REDIRECT_NOISE_RE = re.compile(r"(?:\d*>&\d+|\d*>>?\s*/dev/null)")
_FILE_REDIRECT_RE = re.compile(r"(?:^|[\s\w'\"])(?:1|)?>>?\s*[^\s&|;]")
_PY_WRITE_RE = re.compile(
    r"(?:\bwrite_text\s*\(|\bwrite_bytes\s*\(|\bopen\s*\([^)\n]*['\"][wax+][^'\"]*['\"]|\bshutil\.(?:copy|move|rmtree)\b)"
)
_PY_READ_CMD_RE = re.compile(r"^python3?\s+\S*(?:rows|inspect|read|grep|check|list|dump|show|search)\S*\.py\b")


def parse_iso(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def event_ts(ev):
    return parse_iso(ev.get("timestamp")) or parse_iso(ev.get("written_at"))


def strip_heredocs(cmd):
    """コマンド文字列から heredoc 本文を取り除き、(コマンド部, 本文リスト) を返す。"""
    lines = cmd.splitlines()
    head_lines = []
    bodies = []
    i = 0
    while i < len(lines):
        line = lines[i]
        head_lines.append(line)
        markers = [m.group(1) or m.group(2) or m.group(3) for m in _HEREDOC_START_RE.finditer(line)]
        i += 1
        for tok in markers:
            body = []
            while i < len(lines):
                if lines[i].strip() == tok:
                    i += 1
                    break
                body.append(lines[i])
                i += 1
            bodies.append("\n".join(body))
    return "\n".join(head_lines), bodies


def _command_segments(shell_head):
    segs = []
    for raw in _SEG_SPLIT_RE.split(shell_head):
        s = raw.strip()
        if not s:
            continue
        while True:
            s2 = _ENV_PREFIX_RE.sub("", s).strip()
            if s2 == s:
                break
            s = s2
        if not s or re.match(r"^(?:cd|export)\b", s):
            continue
        segs.append(s)
    return segs


def classify_tool(name, inp):
    if name in ("Read", "Glob", "Grep", "LS", "WebFetch", "WebSearch"):
        return "読む"
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return "書く"
    if name in ("Agent", "Task"):
        return "裏エージェント"
    if name != "Bash":
        return "その他"

    cmd = (inp.get("command") or "").strip() if isinstance(inp, dict) else ""
    if not cmd:
        return "その他"

    shell_head, bodies = strip_heredocs(cmd)
    segs = _command_segments(shell_head)

    if any(_TEST_SEG_RE.search(s) for s in segs):
        return "テスト"
    if any(_BUILD_SEG_RE.search(s) for s in segs):
        return "ビルド"
    if any(_GIT_SEG_RE.search(s) for s in segs):
        return "git"

    cleaned_head = _REDIRECT_NOISE_RE.sub("", shell_head)
    if (
        any(_WRITE_SEG_RE.search(s) for s in segs)
        or _FILE_REDIRECT_RE.search(cleaned_head)
        or any(_PY_WRITE_RE.search(b) for b in bodies)
    ):
        return "書く"

    if any(_READ_SEG_RE.search(s) or _PY_READ_CMD_RE.search(s) for s in segs):
        return "読む"
    if bodies and any(re.match(r"^python3?\b", s) for s in segs):
        # 書き込みのない python heredoc（ログ確認・集計・検索など）は読むに分類
        if any(re.search(r"\b(?:open|read_text|Path|json\.load|print)\b", b) for b in bodies):
            return "読む"

    return "その他"


def merge_spans(spans):
    valid = sorted((s, e) for s, e in spans if s is not None and e is not None and e > s)
    if not valid:
        return []
    merged = [[valid[0][0], valid[0][1]]]
    for s, e in valid[1:]:
        if s <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1][1] = e
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def subtract_spans(spans, cuts):
    if not spans or not cuts:
        return list(spans)
    cuts = merge_spans(cuts)
    out = []
    for s, e in spans:
        cur = s
        for cs, ce in cuts:
            if ce <= cur:
                continue
            if cs >= e:
                break
            if cs > cur:
                out.append((cur, cs))
            cur = max(cur, ce)
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
    return out


def span_seconds(spans):
    return sum((e - s).total_seconds() for s, e in spans)


def analyze_log(path):
    p = pathlib.Path(path)
    events = []
    with p.open("r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if isinstance(d, dict):
                events.append(d)

    timestamps = [t for t in (event_ts(ev) for ev in events) if t is not None]
    if timestamps:
        first_ts = min(timestamps)
        last_ts = max(timestamps)
        elapsed_sec = max(0.0, (last_ts - first_ts).total_seconds())
    else:
        first_ts = None
        last_ts = None
        elapsed_sec = 0.0

    categories = {c: 0 for c in CATEGORIES}
    cat_spans_raw = collections.defaultdict(list)
    tool_spans_raw = []
    bg_agent_spans_raw = []
    bg_bash_spans_raw = []

    pending_tools = {}  # tool_use_id -> (start_ts, name, cat)
    agent_tool_ids = set()
    active_bg_tasks = {}  # task_id -> "agent" | "bash"
    idle_wait_start = None

    result_turns = 0
    has_result = False
    post_result_msg_ids = set()
    post_result_anon_turns = 0

    for ev in events:
        t = ev.get("type")
        ts = event_ts(ev)
        is_main = ev.get("parent_tool_use_id") is None

        if t == "result":
            has_result = True
            result_turns += int(ev.get("num_turns") or 0)
            post_result_msg_ids.clear()
            post_result_anon_turns = 0
            if active_bg_tasks and not pending_tools and idle_wait_start is None and ts is not None:
                idle_wait_start = ts
            continue

        if not is_main:
            continue

        if t == "assistant":
            idle_wait_start = None
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            mid = msg.get("id")
            if mid:
                post_result_msg_ids.add(mid)
            else:
                post_result_anon_turns += 1
            content = msg.get("content") if isinstance(msg.get("content"), list) else []
            has_tool_use = False
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    has_tool_use = True
                    tid = c.get("id")
                    name = str(c.get("name") or "")
                    inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                    cat = classify_tool(name, inp)
                    categories[cat] += 1
                    if name in ("Agent", "Task") and tid:
                        agent_tool_ids.add(tid)
                    if tid:
                        pending_tools[tid] = (ts, name, cat)
            if not has_tool_use and not pending_tools and active_bg_tasks and ts is not None:
                idle_wait_start = ts

        elif t == "user":
            idle_wait_start = None
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            content = msg.get("content") if isinstance(msg.get("content"), list) else []
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    tid = c.get("tool_use_id")
                    info = pending_tools.pop(tid, None)
                    if info is not None:
                        st_ts, name, cat = info
                        if st_ts is not None and ts is not None and ts > st_ts:
                            if name in ("Agent", "Task"):
                                bg_agent_spans_raw.append((st_ts, ts))
                            else:
                                tool_spans_raw.append((st_ts, ts))
                            cat_spans_raw[cat].append((st_ts, ts))

        elif t == "system" and ev.get("subtype") == "task_started":
            task_id = ev.get("task_id")
            tu_id = ev.get("tool_use_id")
            is_agent = (
                (tu_id and tu_id in agent_tool_ids)
                or bool(ev.get("subagent_type"))
                or ev.get("task_type") == "local_agent"
            )
            is_bg = bool(ev.get("is_backgrounded")) or is_agent
            if task_id and is_bg:
                active_bg_tasks[task_id] = "agent" if is_agent else "bash"

        elif t == "system" and ev.get("subtype") == "task_notification":
            task_id = ev.get("task_id")
            tu_id = ev.get("tool_use_id")
            kind = active_bg_tasks.pop(task_id, None)
            if kind is None and tu_id and tu_id in agent_tool_ids:
                kind = "agent"
            if kind is not None and idle_wait_start is not None and ts is not None and ts > idle_wait_start:
                if kind == "agent":
                    bg_agent_spans_raw.append((idle_wait_start, ts))
                else:
                    bg_bash_spans_raw.append((idle_wait_start, ts))
                idle_wait_start = None

    def _clamp(spans):
        if first_ts is None or last_ts is None:
            return []
        out = []
        for s, e in spans:
            cs = max(first_ts, s)
            ce = min(last_ts, e)
            if ce > cs:
                out.append((cs, ce))
        return out

    bg_agent_spans = merge_spans(_clamp(bg_agent_spans_raw))
    bg_bash_spans = subtract_spans(merge_spans(_clamp(bg_bash_spans_raw)), bg_agent_spans)
    bg_all_spans = merge_spans(bg_agent_spans + bg_bash_spans)
    tool_spans = subtract_spans(merge_spans(_clamp(tool_spans_raw)), bg_all_spans)

    bg_wait_agent_sec = span_seconds(bg_agent_spans)
    bg_wait_bash_sec = span_seconds(bg_bash_spans)
    bg_wait_sec = bg_wait_agent_sec + bg_wait_bash_sec
    tool_sec = span_seconds(tool_spans)
    model_sec = max(0.0, elapsed_sec - tool_sec - bg_wait_sec)

    category_sec = {
        c: round(span_seconds(merge_spans(_clamp(cat_spans_raw[c]))), 3)
        for c in CATEGORIES
    }
    post_turns = len(post_result_msg_ids) + post_result_anon_turns
    turns = (result_turns + post_turns) if has_result else post_turns

    return {
        "log": p.name,
        "turns": turns,
        "elapsed_sec": round(elapsed_sec, 3),
        "tool_sec": round(tool_sec, 3),
        "bg_wait_sec": round(bg_wait_sec, 3),
        "bg_wait_agent_sec": round(bg_wait_agent_sec, 3),
        "bg_wait_bash_sec": round(bg_wait_bash_sec, 3),
        "model_sec": round(model_sec, 3),
        "tool_calls": sum(categories.values()),
        "categories": categories,
        "category_sec": category_sec,
    }


def fmt_sec(sec):
    s = int(round(sec))
    if s >= 60:
        return f"{s // 60}分{s % 60:02d}秒"
    return f"{sec:.1f}秒"


def pct(part, whole):
    if whole <= 0:
        return "0%"
    return f"{part / whole * 100:.0f}%"


def format_report(r):
    e = r["elapsed_sec"]
    bg_detail = f"エージェント {fmt_sec(r['bg_wait_agent_sec'])} / 裏Bash {fmt_sec(r['bg_wait_bash_sec'])}"
    lines = [
        f"=== {r['log']}（{r['turns']}手番 / 道具 {r['tool_calls']}回） ===",
        f"  経過時間：      {fmt_sec(e)} ({e:.1f}s)",
        f"  道具の実行：    {fmt_sec(r['tool_sec'])} ({pct(r['tool_sec'], e)})",
        f"  裏待ち：        {fmt_sec(r['bg_wait_sec'])} ({pct(r['bg_wait_sec'], e)}) [{bg_detail}]",
        f"  モデル（他）：  {fmt_sec(r['model_sec'])} ({pct(r['model_sec'], e)})",
        "  道具の種類別：",
    ]
    for c in CATEGORIES:
        cnt = r["categories"][c]
        csec = r["category_sec"][c]
        if cnt > 0 or c in ("読む", "書く", "ビルド", "テスト", "git"):
            lines.append(f"    {c:8s} {cnt:4d}回  ({fmt_sec(csec)})")
    return "\n".join(lines)


def main(argv):
    as_json = False
    read_count_only = False
    paths = []
    for a in argv[1:]:
        if a == "--json":
            as_json = True
        elif a == "--read-count":
            read_count_only = True
        else:
            paths.append(a)
    if not paths:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    rows = [analyze_log(path) for path in paths]
    if read_count_only:
        for r in rows:
            print(r["categories"]["読む"])
        return 0
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    for i, r in enumerate(rows):
        if i > 0:
            print()
        print(format_report(r))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
