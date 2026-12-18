"""Check Nano long-prompt retrieval and streaming on the local llama.cpp server."""

import argparse
import json
import urllib.request


def check(base, count, question, expected):
    notes = "".join(
        f"Entry {i}: Station {i % 37} reported clear weather, with a temperature of "
        f"{i % 32} degrees and light wind.\n"
        for i in range(count)
    )
    prompt = f"The project passphrase is violet maple.\n{notes}{question}"
    data = {
        "model": "mistral-5-nano",
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "max_tokens": 256,
        "temperature": 0,
        "reasoning_effort": "low",
    }
    request = urllib.request.Request(
        base.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
    )
    answer = ""
    with urllib.request.urlopen(request, timeout=600) as response:
        for line in response:
            if line.strip() == b"data: [DONE]":
                break
            if line.startswith(b"data: "):
                for choice in json.loads(line[6:]).get("choices", []):
                    answer += choice["delta"].get("content") or ""
    if answer.strip() != expected:
        raise SystemExit(f"Expected {expected!r}, received {answer[:120]!r}")
    print(f"Passed with {count} entries", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Local llama-server URL including port")
    base = parser.parse_args().base
    check(base, 1200, "What is the project passphrase? Reply only with the two words.", "violet maple")
    check(base, 1320, "Give the passphrase in uppercase, followed by the number 42. "
          "Do not include any other words.", "VIOLET MAPLE 42")
