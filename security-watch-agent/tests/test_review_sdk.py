"""Opt-in loopback SDK integration. No inference or external search service."""

import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from security_watch import orchestrate as app
from security_watch.diagnose import diagnose
from security_watch.review import reference

from .helpers import INVENTORY, URL1
from .test_review import finding, overview


@pytest.mark.skipif(
    os.getenv("WATCH_TEST_SDK") != "1", reason="requires Bun and loopback"
)
def test_native_tools(tmp_path, monkeypatch):
    seen = []
    fetched = []

    class Model(BaseHTTPRequestHandler):
        def do_GET(self):
            fetched.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Mock vendor notice")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            choice = {
                "index": 0,
                "finish_reason": "stop",
                "delta": {"role": "assistant", "content": "Done"},
            }
            if body.get("tools"):
                index = len(seen)
                seen.append(body)
                if index == 3:
                    choice["delta"]["content"] = f"Acme update [{ref}]"
                elif index < len(calls):
                    name, args = calls[index]
                    choice.update(
                        finish_reason="tool_calls",
                        delta={
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": f"call_{index}",
                                    "type": "function",
                                    "function": {
                                        "name": name,
                                        "arguments": json.dumps(args),
                                    },
                                }
                            ],
                        },
                    )
            result = {
                "id": "mock",
                "model": body["model"],
                "created": 1,
                "object": "chat.completion.chunk",
                "choices": [choice],
            }
            if body.get("stream"):
                payload = (
                    "data: " + json.dumps(result) + "\n\ndata: [DONE]\n\n"
                ).encode()
                kind = "text/event-stream"
            else:
                choice["message"] = choice.pop("delta")
                payload = json.dumps(result).encode()
                kind = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    original = app.RUNNER_DIR
    stage = tmp_path / ".state" / "runs" / "test"
    stage.mkdir(parents=True)
    (tmp_path / "node_modules").symlink_to(
        original / "node_modules", target_is_directory=True
    )
    plugin = (original / "review.ts").read_text()
    # Install a synthetic search provider only in the temporary runner.
    (tmp_path / "review.ts").write_text(
        plugin.replace(
            "async setup(ctx) {",
            f"""
        async setup(ctx) {{
          await ctx.websearch.transform(editor => {{
            editor.add({{id:"synthetic", name:"Synthetic", async execute() {{
              return [{{title:"Acme Web App", url:"{URL1}",content:"Example",time:{{}}}}];
            }}}});
            editor.default.set("synthetic");
          }});
    """,
        )
    )
    monkeypatch.setattr(app, "RUNNER_DIR", tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir()
    facts = {"components": {}}
    (archive / "inventory.json").write_text(json.dumps(INVENTORY))
    (archive / "facts.json").write_text(json.dumps(facts))
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        notice = f"http://127.0.0.1:{server.server_port}/notice"
        ref = reference("S", notice)
        calls = [
            ("websearch", {"query": "today security news"}),
            ("webfetch", {"url": notice + "/blocked"}),
            ("webfetch", {"url": notice}),
            None,  # End the discovery session with a digest.
            ("webfetch", {"url": notice + "/blocked"}),
            ("webfetch", {"url": notice}),
            ("submit_findings", {"findings": [finding("Sbad"), finding(ref)]}),
            ("record_review", {"checked_component_ids": ["web-app"]}),
            ("finish_review", overview()),
        ]

        cfg = json.loads((original / "opencode.json").read_text())
        # Permit only the mock notice in this temporary copy, leaving /blocked denied.
        runner = (original / "run.ts").read_text().replace(
            "const NEWS_PROMPT =",
            f'localFetchDenials.push({{ action: "webfetch", resource: "{notice}", effect: "allow" }});\nconst NEWS_PROMPT =',
        )
        (tmp_path / "run.ts").write_text(runner)
        cfg["websearch"]["provider"] = "synthetic"
        cfg["providers"]["llama-cpp"]["settings"] = {
            "baseURL": f"http://127.0.0.1:{server.server_port}/v1",
            "apiKey": "test",
        }
        (tmp_path / "opencode.json").write_text(json.dumps(cfg))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result, _, resolutions, repairs = app.review_run(
                {"deadline_seconds": 30},
                stage,
                archive,
                facts,
                [],
                app.run_runner,
                app.validate_run,
            )
        finally:
            server.shutdown()
            thread.join()
    assert fetched == ["/notice", "/notice"]
    assert len(seen) >= 10
    assert {tool["function"]["name"] for tool in seen[0]["tools"]} == {"websearch", "webfetch"}
    discovery = json.dumps(seen[0]["messages"])
    assert "inventory.json" not in discovery and "facts.json" not in discovery
    news = json.loads((archive / "news.json").read_text())
    assert news == {
        "digest": f"Acme update [{ref}]",
        "sources": {reference("S", URL1): URL1, ref: notice},
    }
    assessment = json.dumps(seen[4]["messages"])
    assert "Acme update" in assessment and ref in assessment
    assert "inventory.json" in assessment and "today security news" not in assessment
    names = {tool["function"]["name"] for tool in seen[4]["tools"]}
    assert {
        "websearch",
        "webfetch",
        "submit_findings",
        "review_status",
        "record_review",
        "finish_review",
    } <= names
    assert not names.intersection({"edit", "write", "bash"})
    assert "Mock vendor notice" in json.dumps(seen[3]["messages"])
    assert "Mock vendor notice" in json.dumps(seen[6]["messages"])
    assert ref in json.dumps(seen[3]["messages"])
    assert "F1" in json.dumps(seen[7]["messages"])
    assert not resolutions and repairs == 0
    diagnostic = diagnose(archive)
    assert diagnostic["metrics"]["submission_errors"] == 1
    assert diagnostic["metrics"]["accepted_findings"] == 1
    assert not diagnostic["errors"]
    assert (archive / "report.json").is_file()
    assert not (archive / "latest.json").exists()
    assert result.report.findings[0].evidence_ids == ["E2"]
