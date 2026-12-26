"""Opt-in checks against Unity CLI. Never open or close an Editor from these tests."""
import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


LAUNCHER = Path(__file__).resolve().parents[2] / "tools/unity_qa.py"
PROJECT = os.getenv("LUCHTAR_TEST_UNITY_PROJECT")
PID = os.getenv("LUCHTAR_TEST_UNITY_PID")


@unittest.skipUnless(PROJECT, "Select a disposable Unity project for live MCP checks")
class UnityMcpTests(unittest.IsolatedAsyncioTestCase):
    async def status(self, expected_tools):
        project = str(Path(PROJECT).resolve(strict=True))
        server = StdioServerParameters(command=sys.executable, args=["-IB", str(LAUNCHER), "mcp", project])
        async with asyncio.timeout(30), stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                tools = (await client.list_tools()).tools
                self.assertCountEqual([tool.name for tool in tools], expected_tools)
                result = await client.call_tool("unity-status", {"project_path": project})
                return result.is_error, json.loads(result.content[0].text)["data"]["instances"]

    @unittest.skipIf(PID, "Requires a project without a connected Editor")
    async def test_disconnected_reports_no_instances(self):
        error, instances = await self.status(["unity-status", "unity-cli-status"])
        self.assertTrue(error)
        self.assertEqual(instances, [])

    @unittest.skipUnless(PID, "Requires a ready Editor with Pipeline")
    async def test_connected_reports_only_the_selected_editor(self):
        error, instances = await self.status(["unity-status"])
        self.assertFalse(error)
        self.assertEqual(len(instances), 1)
        editor = instances[0]
        self.assertEqual(Path(editor["projectPath"]), Path(PROJECT).resolve())
        self.assertEqual(int(editor["pid"]), int(PID))
        self.assertEqual(editor["state"], "ready")
