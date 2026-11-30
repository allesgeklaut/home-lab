import { appendFile, mkdir, readFile, unlink, writeFile } from "node:fs/promises";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import { OpenCode } from "@opencode/sdk";

const RUNNER_DIR = path.dirname(fileURLToPath(import.meta.url));
const AGENT_ID = "security-watch";
const REPORT_FILE = "report.json";
const DEFAULT_DEADLINE_SECONDS = 1800;

const RESEARCH_PROMPT = (reportPath: string, inventory: unknown): string =>
  `Deliver ${REPORT_FILE} at ${reportPath} per your system contract.\n\nInventory JSON:\n${JSON.stringify(inventory)}`;

const USAGE = `Usage:
  bun run run.ts --inventory <path> [--run-dir <path>] [--deadline <seconds>]
  bun run run.ts --dry-run [--inventory <path>] [--run-dir <path>]
  bun run run.ts --help

Options:
  --inventory <path>    sanitized inventory JSON (required for a real run)
  --run-dir <path>      output directory (default: .state/runs/<UTC stamp>)
  --deadline <seconds>  overall deadline (default: ${DEFAULT_DEADLINE_SECONDS})
  --events-log <path>   append every SDK event as JSONL (diagnostics)
  --dry-run             validate inputs without creating an OpenCode session
  --help                show this help

Exit codes:
  0 success
  2 usage or input error
  3 agent contract failure (no web search or invalid report)
  4 deadline exceeded`;

type Cli = {
  readonly inventory?: string;
  readonly runDir?: string;
  readonly eventsLog?: string;
  readonly deadlineSeconds: number;
  readonly dryRun: boolean;
  readonly help: boolean;
};

type Finish =
  | { readonly status: "succeeded" }
  | { readonly status: "failed"; readonly message: string }
  | { readonly status: "interrupted" }
  | { readonly status: "error"; readonly message: string };

function describe(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function fail(code: number, message: string): never {
  process.stderr.write(`${message}\n`);
  process.exit(code);
}

function usageError(message: string): never {
  fail(2, `error: ${message}\n\n${USAGE}`);
}

function parseArgs(argv: string[]): Cli {
  let inventory: string | undefined;
  let runDir: string | undefined;
  let eventsLog: string | undefined;
  let deadlineSeconds = DEFAULT_DEADLINE_SECONDS;
  let dryRun = false;
  let help = false;

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    switch (arg) {
      case "--inventory": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--inventory requires a path");
        inventory = value;
        index += 1;
        break;
      }
      case "--run-dir": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--run-dir requires a path");
        runDir = value;
        index += 1;
        break;
      }
      case "--deadline": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--deadline requires seconds");
        deadlineSeconds = Number(value);
        if (!Number.isFinite(deadlineSeconds) || deadlineSeconds <= 0) {
          usageError("--deadline must be a positive number of seconds");
        }
        index += 1;
        break;
      }
      case "--events-log": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--events-log requires a path");
        eventsLog = value;
        index += 1;
        break;
      }
      case "--dry-run":
        dryRun = true;
        break;
      case "--help":
        help = true;
        break;
      default:
        usageError(`unknown argument: ${arg}`);
    }
  }

  if (!help && !dryRun && inventory === undefined) usageError("--inventory is required");
  return { inventory, runDir, eventsLog, deadlineSeconds, dryRun, help };
}

function utcStamp(): string {
  return new Date()
    .toISOString()
    .replace(/[-:]/g, "")
    .replace(/\.(\d{3})Z$/, "$1000Z");
}

function defaultRunDir(): string {
  return path.join(RUNNER_DIR, ".state", "runs", utcStamp());
}

async function loadInventory(file: string): Promise<unknown> {
  let text: string;
  try {
    text = await readFile(file, "utf8");
  } catch (error) {
    fail(2, `error: cannot read inventory ${file}: ${describe(error)}`);
  }
  try {
    return JSON.parse(text) as unknown;
  } catch (error) {
    fail(2, `error: inventory is not valid JSON: ${describe(error)}`);
  }
}

async function dryRun(cli: Cli): Promise<void> {
  const runDir = path.resolve(cli.runDir ?? defaultRunDir());
  if (cli.inventory !== undefined) {
    await loadInventory(path.resolve(cli.inventory));
  }
  try {
    await mkdir(runDir, { recursive: true });
    const probe = path.join(runDir, ".write-probe");
    await writeFile(probe, "");
    await unlink(probe);
  } catch (error) {
    fail(2, `error: run directory is not writable: ${describe(error)}`);
  }
  process.stdout.write(`dry run ok: ${runDir}\n`);
}

async function run(cli: Cli, startedAt: number): Promise<number> {
  const inventoryArg = cli.inventory;
  if (inventoryArg === undefined) usageError("--inventory is required");

  const inventoryPath = path.resolve(inventoryArg);
  const runDir = path.resolve(cli.runDir ?? defaultRunDir());
  const eventsLogPath = cli.eventsLog === undefined ? undefined : path.resolve(cli.eventsLog);
  const reportPath = path.join(runDir, REPORT_FILE);

  try {
    await mkdir(runDir, { recursive: true });
  } catch (error) {
    fail(2, `error: cannot create run directory ${runDir}: ${describe(error)}`);
  }
  const inventory = await loadInventory(inventoryPath);
  // Absolute path on purpose: the SDK resolves it against the session
  // directory before permission matching, so the workspace-relative edit
  // allow (".state/**") covers it. Do not "fix" this to a relative path.
  const prompt = RESEARCH_PROMPT(reportPath, inventory);

  const abort = new AbortController();
  let expired = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      expired = true;
      abort.abort();
      reject(new Error("deadline"));
    }, cli.deadlineSeconds * 1000);
  });

  try {
    await using opencode = await Promise.race([OpenCode.create(), deadline]);

    let sessionID: string | undefined;
    let searches = 0;
    // Tool success events carry no tool name, so match the call id against the
    // name from the input-start event.
    const toolNames = new Map<string, string>();

    let resolveConnected!: () => void;
    const connected = new Promise<void>((resolve) => {
      resolveConnected = resolve;
    });

    let resolveFinished!: (finish: Finish) => void;
    const finished = new Promise<Finish>((resolve) => {
      resolveFinished = resolve;
    });

    // The event stream has no replay, so connect before prompting; otherwise
    // the first search and execution events could be missed. Unfiltered when
    // logging: the JSONL log is how the port pins real event shapes.
    const eventStream = opencode.events.subscribe(
      eventsLogPath === undefined
        ? {
            types: [
              "session.tool.input.started",
              "session.tool.success",
              "session.execution.succeeded",
              "session.execution.failed",
              "session.execution.interrupted",
            ],
            signal: abort.signal,
          }
        : { signal: abort.signal },
    );

    void (async () => {
      try {
        for await (const event of eventStream) {
          if (eventsLogPath !== undefined) {
            await appendFile(eventsLogPath, `${JSON.stringify(event)}\n`);
          }
          if (event.type === "server.connected") {
            resolveConnected();
            continue;
          }
          if (sessionID === undefined) continue;
          switch (event.type) {
            case "session.tool.input.started":
              if (event.data.sessionID === sessionID) toolNames.set(event.data.id, event.data.name);
              break;
            case "session.tool.success":
              // A denied or failed call is not evidence; count completed searches.
              if (event.data.sessionID === sessionID && toolNames.get(event.data.id) === "websearch") {
                searches += 1;
              }
              break;
            case "session.execution.succeeded":
              if (event.data.sessionID === sessionID) resolveFinished({ status: "succeeded" });
              break;
            case "session.execution.failed":
              if (event.data.sessionID === sessionID) {
                resolveFinished({ status: "failed", message: event.data.error.message });
              }
              break;
            case "session.execution.interrupted":
              if (event.data.sessionID === sessionID) resolveFinished({ status: "interrupted" });
              break;
          }
        }
        resolveFinished({ status: "error", message: "event stream ended" });
      } catch (error) {
        if (!abort.signal.aborted) {
          resolveFinished({ status: "error", message: describe(error) });
        }
      }
    })();

    const ready = await Promise.race([
      connected.then(() => "connected" as const),
      finished,
      deadline,
    ]);
    if (ready !== "connected") {
      if (expired) fail(4, `deadline exceeded after ${cli.deadlineSeconds}s`);
      const detail =
        ready.status === "failed" || ready.status === "error" ? `: ${ready.message}` : "";
      process.stderr.write(`event stream failed before connecting${detail}\n`);
      return 3;
    }

    const session = await Promise.race([
      opencode.sessions.create({ agent: AGENT_ID, location: { directory: RUNNER_DIR } }),
      deadline,
    ]);
    sessionID = session.id;

    // V2 prompt returns once the inbox item is admitted; the run continues in
    // the background, so completion comes from the execution event below.
    await Promise.race([
      opencode.sessions.prompt({ sessionID: session.id, text: prompt }, { signal: abort.signal }),
      deadline,
    ]);

    const finish = await Promise.race([finished, deadline]);
    if (expired) fail(4, `deadline exceeded after ${cli.deadlineSeconds}s`);

    if (finish.status !== "succeeded") {
      const detail = finish.status === "failed" || finish.status === "error" ? `: ${finish.message}` : "";
      process.stderr.write(`agent run did not complete (${finish.status})${detail}\n`);
      return 3;
    }

    // Search count first: a parseable report written without any search is
    // still rejected, so a fabricated report cannot pass on shape alone.
    if (searches === 0) {
      process.stderr.write("agent performed no web search — report rejected\n");
      return 3;
    }

    let reportText: string;
    try {
      reportText = await readFile(reportPath, "utf8");
    } catch {
      process.stderr.write(`report.json missing at ${reportPath} — report rejected\n`);
      return 3;
    }
    try {
      JSON.parse(reportText);
    } catch {
      process.stderr.write(`report.json at ${reportPath} is not valid JSON — report rejected\n`);
      return 3;
    }

    process.stdout.write(
      `${JSON.stringify({
        ok: true,
        searches,
        report: reportPath,
        session: session.id,
        elapsed_ms: Date.now() - startedAt,
      })}\n`,
    );
    return 0;
  } catch (error) {
    if (expired) fail(4, `deadline exceeded after ${cli.deadlineSeconds}s`);
    process.stderr.write(`agent run failed: ${describe(error)}\n`);
    return 3;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

const cli = parseArgs(process.argv.slice(2));
if (cli.help) {
  process.stdout.write(`${USAGE}\n`);
  process.exit(0);
}
if (cli.dryRun) {
  await dryRun(cli);
  process.exit(0);
}
process.exit(await run(cli, Date.now()));
