#!/usr/bin/env python3
"""区切りの会話ログ（stream-json）から、裏のエージェントが終わってから
会話が結果を受け取るまでの待ちすぎ時間（秒）を測る。

使い方：
  python3 dashboard/bg_wait.py [--json] <log.jsonl ...>
"""
import datetime
import json
import pathlib
import sys


def parse_iso(ts):
    if not isinstance(ts, str) or not ts:
        return None
    s = ts.replace("Z", "+00:00")
    try:
        return datetime.datetime.fromisoformat(s)
    except ValueError:
        return None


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

    agent_tool_ids = {}
    for ev in events:
        if ev.get("type") == "assistant" and ev.get("parent_tool_use_id") is None:
            msg = ev.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") in ("Agent", "Task"):
                    tid = c.get("id")
                    inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                    if tid:
                        agent_tool_ids[tid] = str(inp.get("description") or "")

    agent_tasks = {}
    for ev in events:
        if ev.get("type") == "system" and ev.get("subtype") == "task_started":
            task_id = ev.get("task_id")
            tu_id = ev.get("tool_use_id")
            if not task_id:
                continue
            if (tu_id and tu_id in agent_tool_ids) or ev.get("subagent_type"):
                agent_tasks[task_id] = str(ev.get("description") or agent_tool_ids.get(tu_id, ""))

    results = []
    for idx, ev in enumerate(events):
        if ev.get("type") != "system" or ev.get("subtype") != "task_notification":
            continue
        task_id = ev.get("task_id")
        tu_id = ev.get("tool_use_id")
        if not task_id:
            continue
        if task_id not in agent_tasks and not (tu_id and tu_id in agent_tool_ids):
            continue
        done_ts_str = ev.get("written_at")
        done_dt = parse_iso(done_ts_str)
        if done_dt is None:
            continue

        recv_dt = done_dt
        recv_ts_str = done_ts_str
        found_resume = False
        for nxt in events[idx + 1:]:
            w = parse_iso(nxt.get("written_at"))
            if w is not None:
                recv_dt = w
                recv_ts_str = nxt.get("written_at")
            if nxt.get("type") == "assistant" and nxt.get("parent_tool_use_id") is None:
                found_resume = True
                break

        if not found_resume:
            continue
        wait_sec = max(0.0, (recv_dt - done_dt).total_seconds())
        results.append({
            "log": p.name,
            "task_id": task_id,
            "description": str(ev.get("description") or agent_tasks.get(task_id, "")),
            "done_at": done_ts_str,
            "received_at": recv_ts_str,
            "wait_sec": round(wait_sec, 3),
        })
    return results


def fmt_sec(sec):
    s = int(round(sec))
    if s >= 60:
        return f"{s // 60}分{s % 60:02d}秒 ({sec:.1f}s)"
    return f"{sec:.1f}s"


def main(argv):
    as_json = False
    paths = []
    for a in argv[1:]:
        if a == "--json":
            as_json = True
        else:
            paths.append(a)
    if not paths:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    rows = []
    for path in paths:
        rows.extend(analyze_log(path))

    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    if not rows:
        print("裏のエージェントの完了→受け取りの記録なし")
        return 0

    for r in rows:
        done_t = r["done_at"].split("T")[-1][:8]
        recv_t = r["received_at"].split("T")[-1][:8]
        print(f"{r['log']}\t{r['task_id']}\t完了 {done_t} → 受取 {recv_t}\t待ち {fmt_sec(r['wait_sec'])}\t{r['description'][:40]}")
    total = sum(r["wait_sec"] for r in rows)
    mx = max(r["wait_sec"] for r in rows)
    print(f"計 {len(rows)} 件 / 待ち合計 {fmt_sec(total)} / 最大 {fmt_sec(mx)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
