#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""readonly.py 的离线测试：11 个写命令被拒且 transport 零字节。"""

import json
import re
import tempfile
import unittest
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402,F401

from neware_client import Channel, NewareClient, NewareError, Response
from adapters.readonly import READONLY_COMMANDS, ReadOnlyClient

# spec §7.3 的 9 个 + broadcaststop / cancelpause，共 11 个写命令。
WRITE_COMMANDS = (
    "start", "stop", "broadcaststop", "setpause", "cancelpause",
    "light", "resetalarm", "clearflag", "reset", "goto", "continue",
)

SENTINEL = "DO-NOT-LEAK-REQUEST-BODY-42"


def write_body(cmd: str) -> str:
    return (f'<cmd>{cmd}</cmd>\n<list count="1">\n'
            f'<{cmd} ip="127.0.0.1" devtype="27" devid="214" '
            f'subdevid="1" chlid="1" note="{SENTINEL}">true</{cmd}>\n'
            f'</list>')


READONLY_BODIES = {
    "getdevinfo": "<cmd>getdevinfo</cmd>",
    "getchlstatus": (
        '<cmd>getchlstatus</cmd>\n<list count="1">\n'
        '<status ip="127.0.0.1" devtype="27" devid="214" '
        'subdevid="1" chlid="1">true</status>\n</list>'),
    "inquire": (
        '<cmd>inquire</cmd>\n<list count="1">\n'
        '<inquire ip="127.0.0.1" devtype="27" devid="214" '
        'subdevid="1" chlid="1">true</inquire>\n</list>'),
    "inquiredf": (
        '<cmd>inquiredf</cmd>\n<list count="1">\n'
        '<chl ip="127.0.0.1" devtype="27" devid="214" subdevid="1" '
        'chlid="1" testid="332"/>\n</list>'),
    "download": (
        '<cmd>download</cmd>\n'
        '<download ip="127.0.0.1" devtype="27" devid="214" subdevid="1" '
        'chlid="1" auxid="0" testid="332" startpos="1" count="10"/>'),
    "downloadStepLayer": (
        '<cmd>downloadStepLayer</cmd>\n'
        '<downloadStepLayer ip="127.0.0.1" devtype="27" devid="214" '
        'subdevid="1" chlid="1" testid="332" dcir="1"/>'),
}


class SpyTransport:
    """记录每一次 send_recv；请求体不落盘、不解析，只计数。"""

    def __init__(self):
        self.calls = []

    def send_recv(self, payload, timeout=None):
        self.calls.append((payload, timeout))
        match = re.search(rb"<cmd>\s*([^<\s]+)\s*</cmd>", payload)
        cmd = match.group(1).decode("ascii") if match else "unknown"
        return f"<bts><cmd>{cmd}_resp</cmd></bts>".encode("utf-8")

    def total_bytes(self):
        return sum(len(payload) for payload, _ in self.calls)

    def close(self):
        pass


class ReadOnlyClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.audit = self.root / "logs" / "readonly_audit.jsonl"
        self.spy = SpyTransport()
        self.inner = NewareClient(self.spy)
        self.client = ReadOnlyClient(self.inner, audit_path=self.audit)

    def audit_rows(self):
        return [json.loads(line) for line in
                self.audit.read_text(encoding="utf-8").splitlines() if line]

    def test_write_commands_rejected_before_transport(self):
        self.assertEqual(len(WRITE_COMMANDS), 11)
        for cmd in WRITE_COMMANDS:
            with self.assertRaises(NewareError):
                self.client.request(write_body(cmd))
            # 逐个检查：被拒之后 transport 仍然一次都没被调用（零字节）。
            self.assertEqual(self.spy.calls, [], f"{cmd} 不应触达 transport")
            self.assertEqual(self.spy.total_bytes(), 0)

    def test_audit_has_11_lines_without_request_body(self):
        for cmd in WRITE_COMMANDS:
            with self.assertRaises(NewareError):
                self.client.request(write_body(cmd))

        rows = self.audit_rows()
        self.assertEqual(len(rows), 11)
        self.assertEqual(sorted(row["cmd"] for row in rows),
                         sorted(WRITE_COMMANDS))
        self.assertTrue(all(row["event"] == "refused" for row in rows))
        text = self.audit.read_text(encoding="utf-8")
        self.assertNotIn(SENTINEL, text)
        self.assertNotIn("<list", text)
        for row in rows:
            self.assertNotIn("body", row)  # 只有 body_len / body_sha256

    def test_six_whitelist_commands_each_send_once(self):
        self.assertEqual(set(READONLY_BODIES), set(READONLY_COMMANDS))
        for cmd, body in READONLY_BODIES.items():
            response = self.client.request(body)
            self.assertIsInstance(response, Response)
            self.assertEqual(response.cmd, f"{cmd}_resp")
        self.assertEqual(len(self.spy.calls), 6)
        for payload, _ in self.spy.calls:
            self.assertIn(b"<cmd>", payload)
        # 白名单调用不写拒绝审计。
        self.assertFalse(self.audit.exists())

    def test_getattr_only_proxies_whitelist(self):
        self.assertIsInstance(self.client.getdevinfo(), Response)
        self.assertEqual(len(self.spy.calls), 1)

        for name in ("start", "stop", "raw", "transport", "history"):
            with self.assertRaises(AttributeError):
                getattr(self.client, name)

        self.client.download_steplayer(Channel(27, 214, 1, 1))
        self.assertEqual(len(self.spy.calls), 2)

    def test_default_audit_path_lives_under_logs(self):
        # 不真正写默认路径：只检查解析函数，避免测试污染 runtime/logs。
        from paths import LOGS_DIR
        default = ReadOnlyClient(object())
        self.assertEqual(default._resolve_audit_path(),
                         Path(LOGS_DIR) / "readonly_audit.jsonl")


if __name__ == "__main__":
    unittest.main()
