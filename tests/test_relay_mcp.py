#!/usr/bin/env python3
"""agent-relay 代理引き継ぎ（takeover）および stdio MCP サーバー（bin/relay-mcp）のテスト。"""
import json
import os
import pathlib
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # python3 -I 対応
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY_BIN = ROOT / "bin" / "agent-relay"
DONE_BIN = ROOT / "bin" / "relay-done"
MCP_BIN = ROOT / "bin" / "relay-mcp"
SKILL_MD = ROOT / "skills" / "agent-relay-supervisor" / "SKILL.md"


def _make_png():
    def chunk(ctype, data):
        c = ctype + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\xff\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)


class RelayMcpAndTakeoverTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(os.path.realpath(self._td.name))
        self.home = self.base / "relay-home"
        self.repo = self.base / "repo"
        self.repo.mkdir(parents=True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Demo")
        _git(self.repo, "config", "user.email", "demo@example.com")
        (self.repo / "app.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "app.txt")
        _git(self.repo, "commit", "-m", "initial")
        self.c1 = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        (self.repo / "app.txt").write_text("v2\n", encoding="utf-8")
        _git(self.repo, "add", "app.txt")
        _git(self.repo, "commit", "-m", "Q10 update feature")
        self.c2 = _git(self.repo, "rev-parse", "HEAD").stdout.strip()

        self.proj = self.home / "demo"
        self.proj.mkdir(parents=True)
        (self.proj / "config").write_text(f'REPO="{self.repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
        (self.proj / "queue.md").write_text(
            "次の番号：Q12\n\n## 次にやる\n- Q11 既存タスク\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q10 画面実装完了\n",
            encoding="utf-8",
        )
        (self.proj / "browser-context.md").write_text("# Demo 画面ガイド\n- /items を開く\n", encoding="utf-8")
        (self.proj / "intents").mkdir()
        (self.proj / "intents" / "Q10.md").write_text("# 意図メモ\n- 保存ボタンの競合表示\n", encoding="utf-8")

        bc_dir = self.proj / "intents" / "browser-checks"
        bc_dir.mkdir(parents=True)
        self.shot_name = "Q10.C1.20261227T111000Z-a1b2c3d4-1.png"
        (bc_dir / self.shot_name).write_bytes(_make_png())
        self.rep_name = "Q10.C1.20261227T111000Z-a1b2c3d4.json"
        (bc_dir / self.rep_name).write_text(
            json.dumps({
                "verdict": "needs_fix",
                "summary": "緑枠の不具合あり",
                "steps_executed": ["open_tab", "click"],
                "findings": [{"id": "F1", "severity": "bug", "title": "緑枠が付く", "repro": "2タブで同じ値入力"}],
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        ledger = {
            "schema_version": 1,
            "items": {
                "Q10": {
                    "origin": "finish",
                    "completion_id": "Q10:1111",
                    "finished_at": "2026-12-27 12:00:00",
                    "base_oid": self.c1,
                    "head_oid": self.c2,
                    "commits": [self.c2],
                    "summary": "Q10 画面実装完了",
                    "next_check_seq": 3,
                    "checks": [
                        {
                            "id": "C1",
                            "fingerprint": "state_prefix:CHECK:1",
                            "completion_id": "Q10:1111",
                            "kind": "manual_check",
                            "source": "state:CHECK",
                            "hearing_ids": [],
                            "text": "CHECK: 画面の枠を確認",
                            "state": "open",
                            "linked_item": None,
                            "note": "",
                            "evidence": {
                                "kind": "browser_check",
                                "run_id": "20261227T111000Z-a1b2c3d4",
                                "verdict": "needs_fix",
                                "summary": "緑枠の不具合あり",
                                "report_path": f"intents/browser-checks/{self.rep_name}",
                                "screenshots": [f"intents/browser-checks/{self.shot_name}"],
                            },
                            "created_at": "2026-12-27 12:00:00",
                            "resolved_at": None,
                            "resolved_by": None,
                        },
                        {
                            "id": "C2",
                            "fingerprint": "state_prefix:PUBLISH:1",
                            "completion_id": "Q10:1111",
                            "kind": "operational_task",
                            "source": "state:PUBLISH",
                            "hearing_ids": [],
                            "text": "PUBLISH: viewer",
                            "state": "open",
                            "linked_item": None,
                            "note": "",
                            "created_at": "2026-12-27 12:00:00",
                            "resolved_at": None,
                            "resolved_by": None,
                        },
                    ],
                }
            },
        }
        (self.proj / "done-status.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        self.env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(self.home),
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )

    def tearDown(self):
        self._td.cleanup()

    def _run_mcp_session(self, requests):
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
        res = subprocess.run(
            [str(MCP_BIN)],
            input=payload,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        replies = [json.loads(line) for line in res.stdout.splitlines() if line.strip()]
        return replies

    def test_human_answer(self):
        path = self.proj / "done-status.json"
        ledger = json.loads(path.read_text())
        rec = ledger["items"]["Q10"]
        rec["checks"][0]["kind"] = "hearing_added"
        rec["checks"].append(dict(rec["checks"][0], id="C3", kind="undeclared_decision", fingerprint="demo"))
        rec["next_check_seq"] = 4
        path.write_text(json.dumps(ledger))
        def call(name, **args):
            return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "relay_done_" + name, "arguments": dict(project="demo", **args)}}
        link = dict(origin_item="Q10", target_item="Q11", check_id="C1")
        replies = self._run_mcp_session([
            call("resolve", item="Q10", check_id="C1"),
            call("link", **link),
            call("resolve", item="Q10", all_checks=True),
            call("resolve", item="Q10", check_id="C3", human_answer="現状を維持", outcome="kept"),
            call("link", **link, human_answer="計算を変更", cause="その他"),
            call("show", item="Q10"),
        ])
        errors = [r["result"]["isError"] for r in replies]
        self.assertEqual(errors[:2], [True, True])
        self.assertEqual(errors[3:], [False, False, False])
        self.assertIn("現状を維持", replies[-1]["result"]["content"][0]["text"])
        self.assertIn("計算を変更", replies[-1]["result"]["content"][0]["text"])

    def test_mcp_link_to_done_item_and_premise_cause(self):
        path = self.proj / "done-status.json"
        ledger = json.loads(path.read_text(encoding="utf-8"))
        # Q10 の C1 を仮決め（provisional_decision）にし、Q10 には C2 (PUBLISH: viewer) が残る
        ledger["items"]["Q10"]["checks"][0]["kind"] = "provisional_decision"
        ledger["items"]["Q10"]["checks"][0]["source"] = "decisions.md"
        # Q13 を完全完了（done）項目として追加
        ledger["items"]["Q13"] = {
            "origin": "finish",
            "completion_id": "Q13:1",
            "finished_at": "2026-12-27 13:00:00",
            "base_oid": self.c1,
            "head_oid": self.c2,
            "commits": [self.c2],
            "summary": "Q13 前提の仕様変更を反映",
            "next_check_seq": 1,
            "checks": [],
        }
        path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        def call(name, **args):
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "relay_done_" + name, "arguments": dict(project="demo", **args)},
            }

        replies = self._run_mcp_session([
            {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}},
            # 必須項目欠け・不正原因は完全完了先でもエラー
            call("link", origin_item="Q10", target_item="Q13", check_id="C1", cause="前提の機能・決まりが変わった"),
            call("link", origin_item="Q10", target_item="Q13", check_id="C1", human_answer="機能廃止のため閉じる"),
            call("link", origin_item="Q10", target_item="Q13", check_id="C1", human_answer="機能廃止のため閉じる", cause="不正な原因"),
            # 完全完了（Q13）へ原因「前提の機能・決まりが変わった」で紐づけて閉じる
            call(
                "link",
                origin_item="Q10",
                target_item="Q13",
                check_id="C1",
                human_answer="機能廃止のため閉じる",
                cause="前提の機能・決まりが変わった",
            ),
            call("show", item="Q10"),
        ])
        init_res, list_res, err_no_ans, err_no_cause, err_bad_cause, ok_link, show_res = replies
        # initialize の instructions に完全完了済みでも紐づけられる旨が入っている
        self.assertIn("完全完了済み", init_res["result"]["instructions"])
        # tools/list の cause enum に新原因が含まれる
        link_tool = next(t for t in list_res["result"]["tools"] if t["name"] == "relay_done_link")
        self.assertIn("前提の機能・決まりが変わった", link_tool["inputSchema"]["properties"]["cause"]["enum"])
        self.assertTrue(err_no_ans["result"]["isError"])
        self.assertTrue(err_no_cause["result"]["isError"])
        self.assertTrue(err_bad_cause["result"]["isError"])
        self.assertFalse(ok_link["result"]["isError"], ok_link["result"]["content"][0]["text"])
        self.assertIn("Q10 の C1 を Q13（完全完了）に紐づけて閉じた", ok_link["result"]["content"][0]["text"])
        self.assertFalse(show_res["result"]["isError"])
        item = json.loads(show_res["result"]["content"][0]["text"])
        self.assertEqual(item["status"], "publish_pending")
        c1 = next(c for c in item["checks"] if c["id"] == "C1")
        self.assertEqual(c1["state"], "resolved")
        self.assertEqual(c1["human_answer"], "機能廃止のため閉じる")
        self.assertEqual(c1["outcome"], "changed")
        self.assertEqual(c1["cause"], "前提の機能・決まりが変わった")
        self.assertEqual(c1["linked_item"], "Q13")
        self.assertEqual(c1["resolved_by"], "linked_done")

    def test_mcp_not_applicable_and_unverified_outcomes(self):
        path = self.proj / "done-status.json"
        ledger = json.loads(path.read_text(encoding="utf-8"))
        base_c = dict(ledger["items"]["Q10"]["checks"][0])
        # C1: manual_check のまま（非 HUMAN_KINDS 拒否テスト用）、C3/C4/C5: 仮決め等
        ledger["items"]["Q10"]["checks"].extend([
            dict(base_c, id="C3", kind="provisional_decision", source="decisions.md", fingerprint="fp3", text="仮決め1"),
            dict(base_c, id="C4", kind="undeclared_decision", source="intent_review", fingerprint="fp4", text="未届け1"),
            dict(base_c, id="C5", kind="hearing_added", source="git_diff:hearings", fingerprint="fp5", text="ヒアリング1"),
        ])
        ledger["items"]["Q10"]["next_check_seq"] = 6
        path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        def call(name, **args):
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "relay_done_" + name, "arguments": dict(project="demo", **args)},
            }

        replies = self._run_mcp_session([
            {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}},
            # 必須欠け・非HUMAN_KINDSはエラー
            call("resolve", item="Q10", check_id="C3", human_answer="起きない", outcome="not_applicable"),
            call("resolve", item="Q10", check_id="C4", human_answer="進める", outcome="unverified"),
            call("resolve", item="Q10", check_id="C1", human_answer="起きない", outcome="not_applicable", reason="不要"),
            # 正常系：not_applicable / unverified x2
            call("resolve", item="Q10", check_id="C3", human_answer="起きない", outcome="not_applicable", reason="空環境のみ"),
            call("resolve", item="Q10", check_id="C4", human_answer="いったん進める", outcome="unverified", verify_when="本番移行時"),
            call("resolve", item="Q10", check_id="C5", human_answer="あとで確認", outcome="unverified", verify_when="結合テスト時"),
            # list(unverified=True)
            call("list", unverified=True),
            # 付け直し：C4 -> kept、C5 -> link(changed)
            call("resolve", item="Q10", check_id="C4", human_answer="確認して認めた", outcome="kept"),
            call("link", origin_item="Q10", target_item="Q11", check_id="C5", human_answer="やっぱり直す", cause="その他"),
            call("list", unverified=True),
            call("show", item="Q10"),
        ])
        (init_res, list_res, err_na, err_uv, err_non_human,
         ok_na, ok_uv1, ok_uv2, unv_before, ok_rekept, ok_relink, unv_after, show_res) = replies

        instr = init_res["result"]["instructions"]
        self.assertIn("not_applicable", instr)
        self.assertIn("unverified", instr)
        resolve_tool = next(t for t in list_res["result"]["tools"] if t["name"] == "relay_done_resolve")
        self.assertEqual(resolve_tool["inputSchema"]["properties"]["outcome"]["enum"], ["kept", "not_applicable", "unverified"])
        self.assertIn("reason", resolve_tool["inputSchema"]["properties"])
        self.assertIn("verify_when", resolve_tool["inputSchema"]["properties"])
        list_tool = next(t for t in list_res["result"]["tools"] if t["name"] == "relay_done_list")
        self.assertIn("unverified", list_tool["inputSchema"]["properties"])

        self.assertTrue(err_na["result"]["isError"])
        self.assertTrue(err_uv["result"]["isError"])
        self.assertTrue(err_non_human["result"]["isError"])
        self.assertFalse(ok_na["result"]["isError"], ok_na["result"]["content"][0]["text"])
        self.assertFalse(ok_uv1["result"]["isError"], ok_uv1["result"]["content"][0]["text"])
        self.assertFalse(ok_uv2["result"]["isError"], ok_uv2["result"]["content"][0]["text"])

        before_items = json.loads(unv_before["result"]["content"][0]["text"])
        self.assertEqual([(u["item_id"], u["check_id"]) for u in before_items], [("Q10", "C4"), ("Q10", "C5")])
        self.assertFalse(ok_rekept["result"]["isError"], ok_rekept["result"]["content"][0]["text"])
        self.assertFalse(ok_relink["result"]["isError"], ok_relink["result"]["content"][0]["text"])
        self.assertEqual(json.loads(unv_after["result"]["content"][0]["text"]), [])

        item = json.loads(show_res["result"]["content"][0]["text"])
        by_cid = {c["id"]: c for c in item["checks"]}
        self.assertEqual(by_cid["C3"]["outcome"], "not_applicable")
        self.assertEqual(by_cid["C3"]["reason"], "空環境のみ")
        self.assertEqual(by_cid["C4"]["outcome"], "kept")
        self.assertEqual(by_cid["C4"]["answer_history"][0]["outcome"], "unverified")
        self.assertEqual(by_cid["C4"]["answer_history"][0]["verify_when"], "本番移行時")
        self.assertEqual(by_cid["C5"]["outcome"], "changed")
        self.assertEqual(by_cid["C5"]["answer_history"][0]["verify_when"], "結合テスト時")

    def test_mcp_takeover_displays_structured_decision_fields(self):
        path = self.proj / "done-status.json"
        ledger = json.loads(path.read_text(encoding="utf-8"))
        base_c = dict(ledger["items"]["Q10"]["checks"][0])
        ledger["items"]["Q10"]["checks"].extend([
            dict(
                base_c,
                id="C3",
                kind="provisional_decision",
                source="decisions.md",
                fingerprint="fp_struct_1",
                text="決めたことA",
                decision_fields={
                    "screen": "管理 → 取り込み",
                    "trigger": "取り込むを押したとき",
                    "condition": "上限超えのとき",
                    "decision": "最小値0.01で入れる",
                    "example": "40時間・0.01 → 0.01",
                    "basis": "なし",
                },
            ),
            dict(
                base_c,
                id="C4",
                kind="provisional_decision",
                source="decisions.md",
                fingerprint="fp_struct_2",
                text="決めたことB",
                decision_fields={
                    "screen": "管理 → 取り込み",
                    "trigger": "取り込むを押したとき",
                    "condition": "今の前提では起きない：空環境に1回だけのため",
                    "decision": "既存案件は比較のみ",
                    "example": "既存Aあり → 更新しない",
                    "basis": "#10",
                },
            ),
        ])
        ledger["items"]["Q10"]["next_check_seq"] = 5
        path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        replies = self._run_mcp_session([
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "relay_takeover", "arguments": {"project": "demo", "item": "Q10", "format": "markdown"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "relay_takeover", "arguments": {"project": "demo", "item": "Q10", "format": "json"}},
            },
        ])
        md_text = replies[0]["result"]["content"][0]["text"]
        self.assertFalse(replies[0]["result"]["isError"], md_text)
        self.assertIn("    - 画面：管理 → 取り込み", md_text)
        self.assertIn("    - よりどころ：なし", md_text)
        self.assertIn("[根拠なし]", md_text)
        self.assertIn("- 起きない見込み（人の了承後に `--outcome not_applicable` で閉じる）：", md_text)

        js = json.loads(replies[1]["result"]["content"][0]["text"])
        by_cid = {c["id"]: c for c in js["items"][0]["open_checks"]}
        self.assertTrue(by_cid["C3"]["no_basis"])
        self.assertFalse(by_cid["C3"]["likely_not_applicable"])
        self.assertEqual(by_cid["C3"]["decision_fields"]["screen"], "管理 → 取り込み")
        self.assertTrue(by_cid["C4"]["likely_not_applicable"])

    def test_requester_inference_and_mcp_isolation(self):
        claude = {"CLAUDE_CODE_SESSION_ID": "demo-1"}
        codex = {"CODEX_THREAD_ID": "demo-2"}
        cases = [
            (claude, [], "claude:demo-1"),
            (codex, [], "codex:demo-2"),
            ({**claude, **codex}, [], None),
            ({}, [], None),
            ({**claude, **codex}, ["--requester", "agy:demo"], "agy:demo"),
            ({**claude, "RELAY_LANE": "1"}, [], None),
            ({"CODEX_THREAD_ID": "bad id"}, [], None),
            ({"CLAUDE_CODE_SESSION_ID": "x" * 129}, [], None),
        ]
        store = self.proj / "requesters.json"
        for env, options, expected in cases:
            with self.subTest(env=env):
                result = subprocess.run([RELAY_BIN, "demo", "queue-edit", "insert", "--top",
                                         *options, "--", "- Q? demo"], env={**self.env, **env},
                                        capture_output=True, text=True, check=True)
                qid = result.stdout.strip().splitlines()[-1]
                record = json.loads(store.read_text())["items"].get(qid)
                self.assertEqual(expected, record and (record["tool"] + ":" + record["session_id"]))
                self.assertEqual("依頼主なし" in result.stderr, not expected and "RELAY_LANE" not in env)
        self.env.update(codex, RELAY_LANE="1")
        reply = self._run_mcp_session([{
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "relay_queue_insert", "arguments": {"project": "demo", "line": "- Q? demo"}},
        }])[0]["result"]
        self.assertFalse(reply["isError"])
        message = reply["content"][0]["text"]
        qid = re.search(r"^Q[0-9]+$", message, re.M).group()
        self.assertIn(f"依頼主なし。requester set {qid}", message)
        self.assertNotIn(qid, json.loads(store.read_text())["items"])

    def test_unassigned_takeover(self):
        def get(*args):
            result = subprocess.run([RELAY_BIN, "demo", "done-status", "takeover", "--json", *args],
                                    capture_output=True, text=True, check=True, env=self.env)
            return json.loads(result.stdout)
        filtered = get("--requester", "claude:demo")
        self.assertEqual(filtered["items"], [])
        self.assertEqual(filtered["unassigned_counts"]["provisional"], 1)
        self.assertEqual([item["id"] for item in get("--unassigned")["items"]], ["Q10"])

    def test_takeover_cli_bundles_context_and_rejects_traversal_report(self):
        r_md = subprocess.run(
            [str(RELAY_BIN), "demo", "done-status", "takeover"],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("agent-relay 代理引き継ぎバンドル（demo）", r_md.stdout)
        self.assertIn("保存ボタンの競合表示", r_md.stdout)
        self.assertIn("Demo 画面ガイド", r_md.stdout)
        self.assertIn("緑枠が付く", r_md.stdout)
        self.assertIn(self.shot_name, r_md.stdout)
        self.assertIn("app.txt", r_md.stdout)

        r_js = subprocess.run(
            [str(RELAY_BIN), "demo", "done-status", "takeover", "Q10", "--json"],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        bundle = json.loads(r_js.stdout)
        self.assertEqual(bundle["project"], "demo")
        self.assertEqual(len(bundle["items"]), 1)
        shot_paths = bundle["items"][0]["open_checks"][0]["browser_check"]["screenshot_paths"]
        self.assertEqual(len(shot_paths), 1)
        self.assertTrue(os.path.isabs(shot_paths[0]))

        # report_path パストラバーサルでもクラッシュせず警告のみ返す
        lp = self.proj / "done-status.json"
        data = json.loads(lp.read_text(encoding="utf-8"))
        data["items"]["Q10"]["checks"][0]["evidence"]["report_path"] = "../../../etc/passwd"
        lp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        r_bad = subprocess.run(
            [str(RELAY_BIN), "demo", "done-status", "takeover", "Q10", "--json"],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        b_bad = json.loads(r_bad.stdout)
        self.assertIn("許可ディレクトリ外", b_bad["items"][0]["open_checks"][0]["browser_check"]["warning"])

    def test_mcp_stdio_protocol_and_end_to_end_tools(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "relay://playbook"}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "relay_list_projects", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "relay_takeover", "arguments": {"project": "demo", "format": "markdown"}}},
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "relay_queue_insert",
                    "arguments": {
                        "project": "demo",
                        "line": "- Q? MCP 経由で追加した修正タスク",
                        "intent_markdown": "# 意図\n- 緑枠の不具合を直す\n",
                        "requester": "codex:cx-session-1",
                        "requester_label": "代理セッション",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "relay_set_requester",
                    "arguments": {"project": "demo", "item": "Q10", "requester": "agy:conv-999", "label": "引き継ぎ担当"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "relay_done_resolve",
                    "arguments": {"project": "demo", "item": "Q10", "check_id": "C1", "note": "画面確認OK"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "relay_done_resolve_publish",
                    "arguments": {"project": "demo", "target": "viewer", "note": "公開済"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "relay_done_show", "arguments": {"project": "../evil", "item": "Q10"}},
            },
        ]
        replies = self._run_mcp_session(reqs)
        by_id = {r["id"]: r for r in replies}

        # 1) initialize に instructions が自動同梱されている
        self.assertIn("publish_pending", by_id[1]["result"]["instructions"])
        self.assertIn("relay_takeover", by_id[1]["result"]["instructions"])
        # 2-3) resource playbook
        self.assertEqual(by_id[2]["result"]["resources"][0]["uri"], "relay://playbook")
        self.assertIn("代理引き継ぎ", by_id[3]["result"]["contents"][0]["text"])
        # 4) 11 ツールすべて登録
        tool_names = {t["name"] for t in by_id[4]["result"]["tools"]}
        self.assertIn("relay_takeover", tool_names)
        self.assertIn("relay_queue_insert", tool_names)
        self.assertIn("relay_done_resolve_publish", tool_names)
        # 5) list_projects
        self.assertFalse(by_id[5]["result"]["isError"])
        self.assertIn('"name": "demo"', by_id[5]["result"]["content"][0]["text"])
        # 6) takeover
        self.assertFalse(by_id[6]["result"]["isError"])
        self.assertIn("保存ボタンの競合表示", by_id[6]["result"]["content"][0]["text"])
        # 7) queue_insert + intent_stdin + requester
        self.assertFalse(by_id[7]["result"]["isError"], by_id[7]["result"]["content"][0]["text"])
        self.assertTrue((self.proj / "intents" / "Q12.md").is_file())
        req_store = json.loads((self.proj / "requesters.json").read_text(encoding="utf-8"))
        self.assertEqual(req_store["items"]["Q12"]["tool"], "codex")
        # 8) set_requester
        self.assertFalse(by_id[8]["result"]["isError"])
        # 9) resolve C1 -> publish_pending
        self.assertFalse(by_id[9]["result"]["isError"])
        self.assertIn("publish_pending", by_id[9]["result"]["content"][0]["text"])
        # 10) resolve_publish -> 完全 done
        self.assertFalse(by_id[10]["result"]["isError"])
        self.assertIn("Q10", by_id[10]["result"]["content"][0]["text"])
        # 11) 不正案件名拒否
        self.assertTrue(by_id[11]["result"]["isError"])

    def test_skill_exists_and_mcp_has_no_delete_api(self):
        self.assertTrue(SKILL_MD.is_file())
        skill_txt = SKILL_MD.read_text(encoding="utf-8")
        self.assertIn("name: agent-relay-supervisor", skill_txt)
        self.assertIn("done-status takeover", skill_txt)

        mcp_txt = MCP_BIN.read_text(encoding="utf-8")
        forbidden_re = re.compile(r"\b(unlink|rmtree)\b|subprocess\.run\(\s*\[['\"]rm['\"]")
        self.assertIsNone(forbidden_re.search(mcp_txt))


if __name__ == "__main__":
    unittest.main()
