"""Offline lifecycle/media route tests; no Docker or live HTTP."""

import ast
import logging
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock


def routes():
    tree = ast.parse(Path(__file__).with_name("app.py").read_text())
    names = {"handle_view", "handle_catchall", "_route"}
    functions = [node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name in names]
    web = SimpleNamespace(
        Request=object, Response=object, StreamResponse=object,
        json_response=lambda data, status=200: SimpleNamespace(data=data, status=status),
        FileResponse=lambda path: SimpleNamespace(path=path, status=200),
    )
    ns = {"web": web, "os": os, "COMFYUI_CONTAINER": "comfyui",
          "UPSTREAM": "http://upstream", "PortainerContainers": object,
          "log": logging.getLogger(__name__)}
    exec(compile(ast.Module(body=functions, type_ignores=[]), "route-tests", "exec"), ns)
    return ns


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ns = routes()
        self.pc = SimpleNamespace(is_running=AsyncMock(return_value=True))
        self.app = {"portainer": self.pc}
        self.req = SimpleNamespace(app=self.app)

    async def test_cold_view_serves_only_files_within_output(self):
        self.pc.is_running.return_value = False
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "output"
            root.mkdir()
            outside = Path(directory) / "secret"
            outside.write_bytes(b"not output")
            (root / "clip.mp4").write_bytes(b"video")
            (root / "link").symlink_to(outside)
            self.ns["OUTPUT_DIR"] = str(root)
            for query, expected in [
                ({"filename": "clip.mp4"}, 200),
                ({"filename": "clip.mp4", "type": "input"}, 404),
                ({"filename": "../secret"}, 404),
                ({"filename": "link"}, 404),
                ({"filename": "missing"}, 404),
                ({"filename": "secret", "subfolder": str(outside.parent)}, 404),
                ({"filename": "clip\x00.mp4"}, 404),
                ({"filename": "clip.mp4", "subfolder": "mcp-video\x00"}, 404),
            ]:
                self.req.query = query
                self.assertEqual((await self.ns["handle_view"](self.req)).status, expected)

    async def test_prompt_is_cleaned_with_and_without_api_prefix(self):
        sent = []

        async def forward(request, url, body=None):
            sent.append((url, body))

        self.ns.update(_forward=forward, _ensure_running=AsyncMock(return_value=True),
                       clean_prompt_body=lambda body: b"cleaned")
        for path in ("/prompt", "/api/prompt"):
            request = SimpleNamespace(app=self.app, method="POST", path=path,
                                      path_qs=path, read=AsyncMock(return_value=b"raw"))
            await self.ns["handle_catchall"](request)
        self.assertEqual(sent, [("http://upstream/prompt", b"cleaned"),
                                ("http://upstream/api/prompt", b"cleaned")])


if __name__ == "__main__":
    unittest.main()
