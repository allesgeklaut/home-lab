#!/usr/bin/env python3
"""Standalone streaming benchmark for an OpenAI-compatible chat endpoint."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
from threading import Barrier
import time
from urllib import error, request


REASONING_PROMPTS = (
    "A depot receives 168 crates. Three eighths contain apples. Of the rest, "
    "one fifth contain pears and the remainder contain plums. How many of "
    "each are there? Explain your reasoning, then write a first-person "
    "account from the clerk who checks the shipment.",
    "A museum sold 96 tickets: adults paid $14 and children paid $8. "
    "Revenue was $1,080. Determine the two counts and explain how you "
    "checked them. Then write a notice for the museum's newsletter.",
    "Two pumps fill a tank in 12 and 18 minutes respectively. They start "
    "together, but the faster pump stops after four minutes. How long "
    "does the entire fill take? Explain your reasoning, then write a "
    "note about the incident for the next shift.",
)

REWRITE_MODULES = (
    ('Change the default currency from "USD" to "CAD".', '''\
"""Build a daily sales summary from an exported register CSV."""

import argparse
import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

DEFAULT_CURRENCY = "USD"
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Sale:
    day: date
    category: str
    amount: Decimal


def load_sales(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"date", "category", "amount"}
        missing = required.difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"Missing columns: {', '.join(sorted(missing))}")

        for row in reader:
            try:
                day = date.fromisoformat(row["date"].strip())
                category = row["category"].strip() or "Uncategorized"
                amount = Decimal(row["amount"].strip())
                if not amount.is_finite():
                    raise ValueError("amount must be finite")
            except (AttributeError, InvalidOperation, ValueError) as exc:
                raise ValueError(f"Invalid record on line {reader.line_num}") from exc
            yield Sale(day, category, amount)


def summarize(sales, day: date):
    totals = defaultdict(Decimal)
    counts = defaultdict(int)
    for sale in sales:
        if sale.day != day:
            continue
        # Refunds have negative amounts and count as register activity.
        totals[sale.category] += sale.amount
        counts[sale.category] += 1
    return [(name, counts[name], totals[name]) for name in sorted(totals)]


def render(rows, day: date, currency: str):
    lines = [f"Sales for {day:%Y-%m-%d} ({currency})"]
    if not rows:
        lines.append("No register activity.")
        return "\\n".join(lines)

    width = max(len(name) for name, _, _ in rows)
    # Reserve room for the total label even when every category is short.
    width = max(width, len("Total"))
    total = sum((amount for _, _, amount in rows), Decimal())
    transaction_count = sum(count for _, count, _ in rows)
    for name, count, amount in rows:
        lines.append(f"{name:<{width}}  {count:>4}  {amount.quantize(CENT):>12,}")
    lines.append(f"{'Total':<{width}}        {total.quantize(CENT):>12,}")
    lines.append(f"Transactions: {transaction_count:,}")
    average = total / transaction_count
    lines.append(f"Average transaction: {average.quantize(CENT):,} {currency}")
    return "\\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--currency", default=DEFAULT_CURRENCY)
    args = parser.parse_args()
    try:
        rows = summarize(load_sales(args.export), args.day)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\\n")
    print(render(rows, args.day, args.currency))


if __name__ == "__main__":
    main()
'''),
    ("Change the default number of results from 12 to 20.", '''\
"""List the largest regular files in a directory tree."""

import argparse
import heapq
import os
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_LIMIT = 12
UNITS = ("B", "KiB", "MiB", "GiB", "TiB")


@dataclass(frozen=True)
class FileEntry:
    size: int
    relative_path: str


def walk_files(root: Path, include_hidden: bool, on_error):
    def report_error(exc):
        on_error(f"Cannot read directory: {exc}")

    for directory, folders, filenames in os.walk(root, onerror=report_error):
        if not include_hidden:
            folders[:] = [name for name in folders if not name.startswith(".")]
        for name in filenames:
            if not include_hidden and name.startswith("."):
                continue
            path = Path(directory) / name
            try:
                # Do not count links to files outside the selected tree.
                if path.is_symlink() or not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError as exc:
                on_error(f"Cannot inspect {path}: {exc}")
                continue
            yield FileEntry(size, path.relative_to(root).as_posix())


def largest_files(entries, limit: int):
    # Keep memory bounded even when the input contains millions of files.
    return heapq.nsmallest(
        limit,
        entries,
        key=lambda entry: (-entry.size, entry.relative_path),
    )


def format_size(size: int):
    amount = float(size)
    for unit in UNITS:
        if amount < 1024 or unit == UNITS[-1]:
            return f"{size} B" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024


def positive_int(value: str):
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected an integer") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--limit", type=positive_int, default=DEFAULT_LIMIT)
    parser.add_argument("--hidden", action="store_true", help="include hidden files")
    args = parser.parse_args()

    if not args.root.is_dir():
        parser.error(f"not a directory: {args.root}")
    warnings = []
    entries = walk_files(args.root, args.hidden, warnings.append)
    results = largest_files(entries, args.limit)
    if not results:
        print("No matching files.")
    for entry in results:
        print(f"{format_size(entry.size):>12}  {entry.relative_path}")
    for warning in warnings:
        print(warning, file=sys.stderr)
    if warnings:
        # An incomplete scan can still yield useful results, but callers
        # should be able to detect that some directories were skipped.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''),
    ('Change the default output name from "agenda.json" to "schedule.json".', '''\
"""Convert a meeting agenda from plain text to JSON."""

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import time
from pathlib import Path

DEFAULT_OUTPUT = "agenda.json"
HEADER = re.compile(r"^(\\d{2}:\\d{2})\\s+(.+)$")


@dataclass
class AgendaItem:
    start: str
    title: str
    notes: list[str] = field(default_factory=list)


def parse_agenda(lines):
    items = []
    current = None
    previous_start = None
    for line_number, raw in enumerate(lines, 1):
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\\t")):
            if current is None:
                raise ValueError(f"Line {line_number}: note before first item")
            current.notes.append(line.strip())
            continue

        match = HEADER.fullmatch(line)
        if match is None:
            raise ValueError(f"Line {line_number}: expected HH:MM and a title")
        clock, title = match.groups()
        try:
            start = time.fromisoformat(clock)
        except ValueError as exc:
            raise ValueError(f"Line {line_number}: invalid time {clock}") from exc
        if previous_start is not None and start <= previous_start:
            raise ValueError(f"Line {line_number}: start times must increase")
        # Preserve the input's compact HH:MM representation in the output.
        title = title.strip()
        if not title:
            raise ValueError(f"Line {line_number}: title cannot be blank")
        current = AgendaItem(clock, title)
        items.append(current)
        previous_start = start
    return items


def save_agenda(path: Path, items):
    payload = {
        "version": 1,
        "item_count": len(items),
        "items": [asdict(item) for item in items],
    }
    with path.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)
        stream.write("\\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="plain-text agenda")
    parser.add_argument("--output", type=Path, default=Path(DEFAULT_OUTPUT))
    args = parser.parse_args()
    try:
        # Finish validation before opening the destination for writing.
        with args.source.open(encoding="utf-8") as stream:
            items = parse_agenda(stream)
        if not items:
            raise ValueError("The source contains no agenda items")
        if args.source.resolve() == args.output.resolve():
            raise ValueError("Source and destination must be different files")
        save_agenda(args.output, items)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\\n")
    print(f"Wrote {len(items)} agenda items to {args.output}")


if __name__ == "__main__":
    main()
'''),
)

REASONING_LENGTH = " Write at least 500 words in your response."

PARALLEL_PROMPTS = (
    "Find the smallest positive integer that leaves remainders 2, 3, and 4 "
    "when divided by 3, 5, and 7 respectively. Explain and verify your result.",
    "A bag contains 4 red and 5 green marbles. Three are drawn without "
    "replacement. Compute the probability of exactly two red marbles and "
    "verify it using two methods.",
    "A rectangular garden has integer side lengths, perimeter 54, and area "
    "170. Find its dimensions and explain why no other pair works.",
    "Three workers can finish a job alone in 6, 8, and 12 hours. The first "
    "works alone for an hour, then all three work together. When is the job "
    "done? Show your reasoning and check the result.",
)

NEEDLE = "violet-harbor-7319"


def long_prompt():
    # Common words usually tokenize to roughly one token each with a leading space.
    words = (
        "river stone garden apple winter summer road house paper chair "
        "window field bridge rain cloud lake forest light night book "
        "green yellow silver morning train water tree door floor table "
        "bird horse bread salt wind hill north south west east"
    ).split()
    rng = random.Random(4364)
    lines = ["The following is a synthetic archive. A single record is tagged NEEDLE."]
    for index in range(970):
        if index == 563:
            lines.append(f"NEEDLE: {NEEDLE}")
        lines.append(" ".join(rng.choices(words, k=99)) + ".")
    lines.append("Return only the exact value of the record tagged NEEDLE.")
    return "\n".join(lines)


def events(response):
    """Yield SSE data payloads, including multi-line events."""
    data = []
    for line in response:
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
        elif line == "data":
            data.append("")
        elif line.startswith("data:"):
            value = line[5:]
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        yield "\n".join(data)


def benchmark(args, key, label, prompt, cap, temperature, expected=None, gate=None):
    payload = json.dumps({
        "model": args.model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": cap,
        "temperature": temperature,
        "reasoning_effort": "high",
        "stream": True,
        "stream_options": {"include_usage": True},
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    record = {
        "case": label, "model": args.model, "max_tokens": cap,
        "temperature": temperature, "finish_reason": None, "usage": None,
    }
    first = None
    content = []
    text_preview = ""
    done = False
    if gate is not None:
        gate.wait()
    start = time.perf_counter()
    try:
        req = request.Request(args.url, data=payload, headers=headers, method="POST")
        with request.urlopen(req, timeout=args.timeout) as response:
            for event in events(response):
                if event == "[DONE]":
                    done = True
                    break
                chunk = json.loads(event)
                if chunk.get("error"):
                    record["error"] = "Endpoint returned an SSE error"
                    break
                if chunk.get("usage") is not None:
                    record["usage"] = chunk["usage"]
                for choice in chunk.get("choices") or ():
                    delta = choice.get("delta") or {}
                    text = delta.get("content")
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    has_text = isinstance(text, str) and bool(text)
                    has_reasoning = isinstance(reasoning, str) and bool(reasoning)
                    if first is None and (has_text or has_reasoning):
                        first = time.perf_counter()
                    if has_text:
                        text_preview += text[:max(0, 180 - len(text_preview))]
                        if expected is not None:
                            content.append(text)
                    if choice.get("finish_reason") is not None:
                        record["finish_reason"] = choice["finish_reason"]
    except error.HTTPError as exc:
        record["error"] = f"HTTP {exc.code}"
        exc.close()
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        record["error"] = type(exc).__name__

    end = time.perf_counter()
    usage = record["usage"] or {}
    if not isinstance(usage, dict):
        usage = {}
    completion = usage.get("completion_tokens")
    if "error" not in record:
        if not done and record["finish_reason"] is None:
            record["error"] = "Stream ended without a terminal event"
        elif first is None:
            record["error"] = "Stream contained no text or reasoning"
        elif not isinstance(completion, int) or completion < 0:
            record["error"] = "Missing or invalid completion_tokens in stream usage"
    decode_time = end - first if first is not None else None
    record.update(
        wall_s=end - start,
        ttft_s=first - start if first is not None else None,
        decode_s=decode_time,
        decode_tok_s=(completion - 1) / decode_time
        if isinstance(completion, int) and completion >= 1 and decode_time else None,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=completion,
        total_tokens=usage.get("total_tokens"),
        text_preview=text_preview,
    )
    if expected is not None:
        record["expected"] = expected
        record["exact_match"] = "".join(content).strip() == expected
    record["ok"] = "error" not in record and record.get("exact_match", True)
    return record


def emit(record):
    print(json.dumps(record, ensure_ascii=True), flush=True)


def run_parallel(args, key):
    # Start all four HTTP requests together, after each worker prepares its payload.
    gate = Barrier(len(PARALLEL_PROMPTS) + 1)
    with ThreadPoolExecutor(max_workers=len(PARALLEL_PROMPTS)) as pool:
        futures = [
            pool.submit(benchmark, args, key, f"short.parallel.{index}",
                        prompt + REASONING_LENGTH,
                        512, 0.7, gate=gate)
            for index, prompt in enumerate(PARALLEL_PROMPTS, 1)
        ]
        start = time.perf_counter()
        gate.wait()
        records = [future.result() for future in futures]
        wall = time.perf_counter() - start
    succeeded = [record for record in records if record["ok"]]
    tokens = sum(record["completion_tokens"] for record in succeeded)
    for record in records:
        emit(record)
    emit({
        "case": "short.parallel.aggregate", "model": args.model,
        "requests": len(records), "successes": len(succeeded),
        "wall_s": wall, "completion_tokens": tokens,
        "aggregate_tok_s": tokens / wall,
    })
    return len(succeeded) == len(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Full /v1/chat/completions URL")
    parser.add_argument("--model", required=True, help="Model ID sent in the request")
    parser.add_argument("--suite", choices=("warm", "short", "long", "prose", "all"), default="all")
    parser.add_argument("--timeout", type=float, default=600,
                        help="Socket timeout in seconds (default: 600)")
    args = parser.parse_args()
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be positive and finite")
    key = os.environ.get("BENCH_KEY")
    ok = True

    def run(label, prompt, cap, temperature, expected=None):
        nonlocal ok
        record = benchmark(args, key, label, prompt, cap, temperature, expected)
        emit(record)
        ok = record["ok"] and ok

    if args.suite in ("warm", "all"):
        run("warm", "What is 17 + 26? Answer with only the number.", 128, 0, "43")
    if args.suite in ("short", "all"):
        for index, (reasoning, (edit, module)) in enumerate(
            zip(REASONING_PROMPTS, REWRITE_MODULES), 1
        ):
            run(f"short.{index}.reasoning", reasoning + REASONING_LENGTH, 512, 0.7)
            rewrite = (
                f"{edit} Return the same complete Python module with only that "
                "change. Keep all existing comments and formatting. Output code "
                f"only, without Markdown fences.\n\n{module}"
            )
            run(f"short.{index}.rewrite", rewrite, 512, 0.7)
        ok = run_parallel(args, key) and ok
    if args.suite in ("long", "all"):
        run("long.needle", long_prompt(), 512, 0, NEEDLE)
    if args.suite == "prose":
        for index, (_, module) in enumerate(REWRITE_MODULES, 1):
            prompt = (
                "Write a tutorial of about 600 words for a junior developer "
                "explaining how the Python module below works. Structure it "
                "with headings and include examples of inputs and expected results."
                f"\n\n{module}"
            )
            run(f"prose.{index}", prompt, 1024, 0.7)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
