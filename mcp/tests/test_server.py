"""Run with: python3 -m unittest discover -s mcp/tests -v."""

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))

import server  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.shared.memory import create_client_server_memory_streams  # noqa: E402


class BridgeCommandTests(unittest.TestCase):
    def setUp(self):
        self.bridge = server.Bridge()

    def test_command_targets_container_script(self):
        command = self.bridge.command("tree", path="0.1", depth=4, no_text=True)
        self.assertEqual(
            command,
            ["docker", "exec", "-i", "-u", "abc", "wechat-selkies",
             "/scripts/mcp/run.sh", "tree", "--path", "0.1", "--depth", "4", "--no-text"],
        )

    def test_false_flags_are_omitted(self):
        command = self.bridge.command("windows", all=False)
        self.assertNotIn("--all", command)

    def test_call_parses_json(self):
        process = subprocess.CompletedProcess([], 0, '{"windows":[]}', "")
        with patch.object(server.subprocess, "run", return_value=process):
            self.assertEqual(self.bridge.call("windows"), {"windows": []})

    def test_bridge_error_message_is_used(self):
        process = subprocess.CompletedProcess([], 1, '{"error":"no WeChat window"}', "")
        with patch.object(server.subprocess, "run", return_value=process):
            with self.assertRaisesRegex(server.BridgeError, "no WeChat window"):
                self.bridge.call("windows")

    def test_missing_docker_is_reported(self):
        with patch.object(server.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(server.BridgeError, "docker CLI"):
                self.bridge.call("windows")

    def test_timeout_is_reported(self):
        with patch.object(
            server.subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 1)
        ):
            with self.assertRaisesRegex(server.BridgeError, "timed out"):
                self.bridge.call("windows")


class FakeBridge:
    def __init__(self):
        self.calls = []

    def call(self, command, **options):
        self.calls.append((command, options))
        if command == "windows":
            return [{"path": "0.0", "name": "微信", "role": "frame"}]
        if command == "chat":
            return {"path": "0.0.0", "text": "你好"}
        if command == "tree":
            return {"nodes": []}
        return {"ok": True}


class McpProtocolTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBridge()
        self.original = server.bridge
        server.bridge = lambda: self.fake

    def tearDown(self):
        server.bridge = self.original

    def run_session(self, callback):
        async def main():
            streams = create_client_server_memory_streams()
            async with streams as (client_streams, server_streams):
                read, write = server_streams

                async def run_server():
                    await server.mcp._mcp_server.run(
                        read, write, server.mcp._mcp_server.create_initialization_options()
                    )

                task = asyncio.create_task(run_server())
                cr, cw = client_streams
                async with ClientSession(cr, cw) as session:
                    await session.initialize()
                    await callback(session)
                task.cancel()

        asyncio.run(main())

    def test_tools_are_structured_and_never_screenshot(self):
        async def check(session):
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            self.assertIn("list_windows", names)
            self.assertIn("read_chat", names)
            self.assertIn("find_elements", names)
            self.assertIn("type_text", names)
            self.assertNotIn("screenshot", names)
            self.assertNotIn("zoom", names)

        self.run_session(check)

    def test_list_windows_returns_bridge_data(self):
        async def check(session):
            result = await session.call_tool("list_windows", {})
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["windows"][0]["name"], "微信")
            self.assertEqual(self.fake.calls[-1][0], "windows")

        self.run_session(check)

    def test_read_chat_returns_text(self):
        async def check(session):
            result = await session.call_tool("read_chat", {})
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["text"], "你好")

        self.run_session(check)

    def test_tree_passes_depth_and_text_flag(self):
        async def check(session):
            await session.call_tool("get_ui_tree", {"path": "0.0", "max_depth": 4, "include_text": False})
            self.assertEqual(self.fake.calls[-1][0], "tree")
            self.assertEqual(self.fake.calls[-1][1], {"path": "0.0", "depth": 4, "no_text": True})

        self.run_session(check)

    def test_find_requires_query_or_role(self):
        async def check(session):
            result = await session.call_tool("find_elements", {})
            self.assertTrue(result.isError)

        self.run_session(check)

    def test_invalid_key_is_rejected_before_bridge(self):
        async def check(session):
            result = await session.call_tool("press_key", {"keys": "ctrl+s; reboot"})
            self.assertTrue(result.isError)
            self.assertEqual(self.fake.calls, [])

        self.run_session(check)


if __name__ == "__main__":
    unittest.main()