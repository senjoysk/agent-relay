#!/usr/bin/env python3
"""agent-relay の窓口（desk）の下ごしらえ。LLM を呼ばずに済む所をここで行う。

使い方：
  desk.py events   <DIR>              … 前回から増えた出来事（区切りの終わり・STOP・新しい暫定案）を pending に足す
  desk.py messages <DIR> <fetch.jsonl> … Teams の自分あてメモから、cursor より新しい「r 」で始まる文を pending に足す
  desk.py snapshot <DIR>              … いまの様子（state・動いているか・次の項目・使用量）を出す
置き場所：<DIR>/desk/（seen.json・cursor・pending.md）
"""
import ctypes, ctypes.util, fcntl, html, json, os, re, struct, subprocess, sys, time
from datetime import datetime, timezone


def p(d, *a):
    return os.path.join(d, *a)


def read(path, default=""):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return default


def append_pending(d, lines):
    if not lines:
        return
    with open(p(d, "desk", "pending.md"), "a", encoding="utf-8") as f:
        for line in lines:
            f.write(line.rstrip("\n") + "\n")


def done_line(d, item):
    """queue.md の「済んだもの」から、その項目の行を出す（長いので切る）"""
    s = read(p(d, "queue.md"))
    m = re.search(r"^## 済んだもの\n(.*)", s, re.M | re.S)
    if not m:
        return ""
    for line in m.group(1).splitlines():
        if line.startswith(f"- {item} ") or line.startswith(f"- {item}："):
            return line[:400]
    return ""


def events(d):
    seen_path = p(d, "desk", "seen.json")
    seen = json.loads(read(seen_path, "{}") or "{}")
    usage = read(p(d, "usage.tsv")).splitlines()
    decisions = [l for l in read(p(d, "decisions.md")).splitlines() if l.startswith("- ")]
    state = (read(p(d, "state")).splitlines() or [""])[0].strip()
    first = not seen
    out = []
    if not first:
        for row in usage[seen.get("usage", len(usage)):]:
            c = row.split("\t")
            if len(c) >= 9 and c[0] != "開始":
                out.append(f"[区切りの終わり] {c[1]}（{c[2]}・{c[3]}分・${c[4]}・{c[8]}） {done_line(d, c[1])}")
            elif row.strip():
                out.append(f"[区切りの警告] {row.strip()}")
        for line in decisions[seen.get("decisions", len(decisions)):]:
            out.append(f"[新しい暫定案] {line[2:]}")
        if state != seen.get("state") and not state.startswith(("RUNNING", "CONTINUE")):
            out.append(f"[状態] {state}")
        was = seen.get("running", False)
        now = running(d)
        if was and not now:
            out.append(f"[リレーが止まった] state：{state}")
        if not was and now:
            out.append("[リレーを始めた]")
    seen = {"usage": len(usage), "decisions": len(decisions), "state": state, "running": running(d)}
    with open(seen_path, "w", encoding="utf-8") as f:
        json.dump(seen, f, ensure_ascii=False)
    append_pending(d, out)


def text_of(body):
    t = re.sub(r"<br\s*/?>|</p>", "\n", body or "")
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t).replace("\xa0", " ").strip()


def parse_time(s):
    s = s.replace("Z", "+00:00")
    m = re.match(r"(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)", s)
    if m:
        frac = (m.group(2) or ".0")[:7]
        s = m.group(1) + frac.ljust(7, "0") + m.group(3)
    return datetime.fromisoformat(s)


def messages(d, fetch):
    msgs = []
    with open(fetch, encoding="utf-8") as f:
        for line in f:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") != "user":
                continue
            for c in ev.get("message", {}).get("content", []) or []:
                if not isinstance(c, dict) or c.get("type") != "tool_result":
                    continue
                for t in c.get("content") or []:
                    if isinstance(t, dict) and t.get("type") == "text":
                        try:
                            msgs.append(json.loads(t["text"]))
                        except ValueError:
                            pass
    if not msgs:
        sys.exit(3)  # 読めなかった（cursor は進めない）
    cur_path = p(d, "desk", "cursor")
    cur = read(cur_path).strip()
    if not cur:
        # 初めて：今までのメモは読まない
        cur = datetime.now(timezone.utc).isoformat()
    cur_t = parse_time(cur)
    new = [m for m in msgs if m.get("createdDateTime") and parse_time(m["createdDateTime"]) > cur_t]
    new.sort(key=lambda m: parse_time(m["createdDateTime"]))
    out = []
    for m in new:
        t = text_of(m.get("bodyPreview"))
        if re.match(r"^[rRｒ][ 　]", t):
            out.append(f"[人からの指示] {t[2:].strip()}  （{m['createdDateTime']}・全文は {m.get('uri')}）")
    newest = max([cur_t] + [parse_time(m["createdDateTime"]) for m in new])
    with open(cur_path, "w") as f:
        f.write(newest.isoformat())
    append_pending(d, out)


def _proc_args_native(pid_int):
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        mib = (ctypes.c_int * 3)(1, 49, pid_int)
        size = ctypes.c_size_t(0)
        if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value <= 4:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
            return None
        raw = buf.raw[: size.value]
        argc = struct.unpack("i", raw[:4])[0]
        rest = raw[4:]
        idx = rest.find(b"\x00")
        if idx == -1:
            return None
        i = idx
        while i < len(rest) and rest[i] == 0:
            i += 1
        out = []
        for _ in range(max(0, argc)):
            end = rest.find(b"\x00", i)
            if end == -1:
                break
            out.append(rest[i:end].decode("utf-8", "replace"))
            i = end + 1
        return " ".join(out) if out else None
    except Exception:
        return None


def _is_relay_proc(pid, kind="coordinator"):
    try:
        pid_int = int(pid)
        if pid_int <= 0:
            return False
        os.kill(pid_int, 0)
    except (OSError, ValueError, TypeError):
        return False
    args = _proc_args_native(pid_int)
    if args is None:
        try:
            res = subprocess.run(
                ["/bin/ps", "-p", str(pid_int), "-o", "args="],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            if res.returncode != 0:
                return False
            args = res.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return False
    if kind == "service":
        return "relay-service" in args
    return "agent-relay" in args


def running(d):
    lock_path = p(d, "run.lock")
    if os.path.exists(lock_path):
        fd = None
        try:
            fd = os.open(lock_path, os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            return True
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    meta_raw = read(p(d, "run.json"))
    if meta_raw.strip():
        try:
            meta = json.loads(meta_raw)
            if isinstance(meta, dict):
                if _is_relay_proc(meta.get("coordinator_pid"), "coordinator"):
                    return True
                if _is_relay_proc(meta.get("service_pid"), "service"):
                    return True
        except ValueError:
            pass
    pid = read(p(d, "running.pid")).strip()
    if not pid:
        return False
    return _is_relay_proc(pid, "coordinator")


def snapshot(d):
    st = read(p(d, "state")).strip()
    q = read(p(d, "queue.md"))
    m = re.search(r"^## 次にやる\n(.*?)(?=^## )", q, re.M | re.S)
    nxt = [l[:160] for l in (m.group(1).splitlines() if m else []) if l.startswith("- ")][:3]
    usage = [l for l in read(p(d, "usage.tsv")).splitlines() if "\t" in l][-3:]
    logs = sorted(os.listdir(p(d, "log"))) if os.path.isdir(p(d, "log")) else []
    cur = ""
    if running(d) and logs:
        age = int((time.time() - os.path.getmtime(p(d, "log", logs[-1]))) / 60)
        start = logs[-1][9:13]
        cur = f"いまの区切りは {start[:2]}:{start[2:]} に始まった（ログの最後の動きは {age} 分前）"
    print("## いまの様子（シェルが集めた）")
    print(f"- リレー：{'動いている' if running(d) else '止まっている'}。{cur}")
    print(f"- state：{st.replace(chr(10), ' ／ ')}")
    print(f"- 申し送り（handover）：{read(p(d, 'handover')).strip().replace(chr(10), ' ／ ') or 'なし'}")
    print(f"- 終わる時刻（until）：{read(p(d, 'until')).strip() or 'なし'}")
    print(f"- モデルの指定（models）：{read(p(d, 'models')).strip().replace(chr(10), '、') or 'なし'}")
    first = (read(p(d, "stop")).splitlines() or [""])[0].strip()
    kind = "すぐ停止" if first == "now" else "終わったら停止"
    print(f"- 停止の印：{kind + 'が頼まれている' if os.path.exists(p(d, 'stop')) else 'なし'}")
    inbox = [f for f in os.listdir(p(d, "inbox"))] if os.path.isdir(p(d, "inbox")) else []
    print(f"- 区切りの会話にまだ渡していない inbox：{len([f for f in inbox if f.endswith('.md')])} 件")
    print("- 次にやる（上から3つ）：")
    for l in nxt:
        print(f"  {l}")
    print("- 最近の区切り（開始・項目・モデル・分・費用・…・結果）：")
    for l in usage:
        print(f"  {l}")


if __name__ == "__main__":
    cmd, d = sys.argv[1], sys.argv[2]
    os.makedirs(p(d, "desk"), exist_ok=True)
    {"events": lambda: events(d),
     "messages": lambda: messages(d, sys.argv[3]),
     "snapshot": lambda: snapshot(d)}[cmd]()
