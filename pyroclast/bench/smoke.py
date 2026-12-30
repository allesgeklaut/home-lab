"""Run with docker exec pyroclast-nano python3 -I /bench/smoke.py [--tools-only]."""
import base64
import io
import json
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8083"


def memory():
    fields = {k: int(v.split()[0]) for k, v in
              (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
    print("Host GiB: used %.2f, available %.2f" % (
        (fields["MemTotal"] - fields["MemAvailable"]) / 2**20, fields["MemAvailable"] / 2**20))


def chat(messages, **options):
    payload = dict(model="nemochonk", messages=messages, temperature=0, stream=True,
                   reasoning_effort="low", max_tokens=512, **options)
    req = urllib.request.Request(BASE + "/v1/chat/completions", json.dumps(payload).encode(),
                                 {"Content-Type": "application/json"})
    started = time.monotonic()
    answer = {"role": "assistant", "content": "", "reasoning_content": ""}
    calls = {}
    finish = None
    with urllib.request.urlopen(req, timeout=100) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            chunk = json.loads(data)
            if "error" in chunk:
                raise RuntimeError(chunk["error"])
            for choice in chunk.get("choices", []):
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or {}
                for field in ("content", "reasoning_content"):
                    answer[field] += delta.get(field) or ""
                for item in delta.get("tool_calls") or []:
                    c = calls.setdefault(item["index"], {"id": "", "type": "", "function": {"name": "", "arguments": ""}})
                    for field in ("id", "type"):
                        c[field] += item.get(field) or ""
                    for field in ("name", "arguments"):
                        c["function"][field] += (item.get("function") or {}).get(field) or ""
        else:
            raise RuntimeError("Missing end of stream")
    if calls:
        answer["tool_calls"] = list(calls.values())
    print(f"{time.monotonic()-started:.2f}s {finish}: {answer['content'][:120]}",
          [c["function"] for c in calls.values()])
    memory()
    return answer, finish


def tools():
    choices = [{"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": {"sku": {"type": "string"}}, "required": ["sku"]}}}
        for name, desc in [("find_bin", "Find the warehouse bin for a product SKU."),
                           ("get_price", "Get a product price by SKU.")]]
    history = [{"role": "user", "content": "Look up the warehouse bin for SKU AB-731 using the available tools. Reply with just the bin code."}]
    msg, finish = chat(history, tools=choices)
    assert finish == "tool_calls" and len(msg["tool_calls"]) == 1
    call = msg["tool_calls"][0]
    assert call["id"] and call["type"] == "function" and call["function"]["name"] == "find_bin"
    sku = json.loads(call["function"]["arguments"])
    assert sku == {"sku": "AB-731"}
    result = {"bin": {"AB-731": "K9-042"}[sku["sku"]]}
    history.extend([msg, {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)}])
    reply, finish = chat(history, tools=choices)
    assert finish == "stop" and reply["content"].strip() == result["bin"]
    print("PASS: tool selection, arguments and round trip")


def vision():
    from PIL import Image, ImageDraw
    for left, right in [("blue", "yellow"), ("yellow", "blue")]:
        frame = Image.new("RGB", (560, 336), left)
        ImageDraw.Draw(frame).rectangle((280, 0, 559, 335), fill=right)
        buf = io.BytesIO()
        frame.save(buf, format="PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        reply, finish = chat([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": "Give the two colors from left to right, separated by a comma. Only the colors."}]}])
        assert finish == "stop" and reply["content"].strip().lower().replace(" ", "").rstrip(".") == f"{left},{right}"
    print("PASS: two PNGs with reversed colors and identical prompts")


if __name__ == "__main__":
    health = json.load(urllib.request.urlopen(BASE + "/health", timeout=10))
    print("Model:", health.get("model"), "Vision:", health.get("vision"))
    memory()
    tools()
    if "--tools-only" not in sys.argv:
        assert health["vision"], "Vision disabled"
        vision()
