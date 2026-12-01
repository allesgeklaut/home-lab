import { appendFile, mkdir, readFile, unlink, writeFile } from "node:fs/promises";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import { OpenCode } from "@opencode/sdk";

const RUNNER_DIR = path.dirname(fileURLToPath(import.meta.url));
const AGENT_ID = "security-watch";
const REPORT_FILE = "report.json";
const DEFAULT_DEADLINE_SECONDS = 1800;

const RESEARCH_PROMPT = (
  reportPath: string,
  scopePath: string,
  inventory: unknown,
  full: unknown,
  standing: unknown,
  mandates: unknown,
): string =>
  `Deliver ${REPORT_FILE} at ${reportPath} per your system contract.

Final scope file (the contract inventory; append news-matched components here, never remove any): ${scopePath}
Final scope JSON: ${JSON.stringify(inventory)}

Full sanitized component list (triage reference only; do not research every entry):
${JSON.stringify(full)}

Standing items to re-verify:
${JSON.stringify(standing)}

Mandated news searches (each substring must appear verbatim in a successful websearch query):
${JSON.stringify(mandates)}`;

const USAGE = `Usage:
  bun run run.ts --inventory <path> [--run-dir <path>] [--deadline <seconds>]
                 [--standing <path>] [--triage <path>]
  bun run run.ts --resume <session> --message <text> [--run-dir <path>] [--deadline <seconds>]
  bun run run.ts --dry-run [--inventory <path>] [--run-dir <path>]
  bun run run.ts --help

Options:
  --inventory <path>    final scope inventory JSON (required for a real run)
  --run-dir <path>      output directory (default: .state/runs/<UTC stamp>)
  --deadline <seconds>  overall deadline (default: ${DEFAULT_DEADLINE_SECONDS})
  --events-log <path>   append every SDK event as JSONL (diagnostics)
  --standing <path>     standing findings JSON list for re-verification
  --triage <path>       full component list and mandated news queries JSON
  --resume <session>    repair round: continue an existing session with the correction message
  --message <text>      correction message sent with --resume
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
  readonly standing?: string;
  readonly triage?: string;
  readonly resume?: string;
  readonly message?: string;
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
  let standing: string | undefined;
  let triage: string | undefined;
  let resume: string | undefined;
  let message: string | undefined;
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
      case "--standing": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--standing requires a path");
        standing = value;
        index += 1;
        break;
      }
      case "--triage": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--triage requires a path");
        triage = value;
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
      case "--resume": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--resume requires a session id");
        resume = value;
        index += 1;
        break;
      }
      case "--message": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--message requires text");
        message = value;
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

  if (!help && !dryRun && resume === undefined && inventory === undefined) {
    usageError("--inventory is required");
  }
  return {
    inventory,
    runDir,
    eventsLog,
    standing,
    triage,
    resume,
    message,
    deadlineSeconds,
    dryRun,
    help,
  };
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

async function loadJson(file: string, label: string): Promise<unknown> {
  let text: string;
  try {
    text = await readFile(file, "utf8");
  } catch (error) {
    fail(2, `error: cannot read ${label} ${file}: ${describe(error)}`);
  }
  try {
    return JSON.parse(text) as unknown;
  } catch (error) {
    fail(2, `error: ${label} is not valid JSON: ${describe(error)}`);
  }
}

async function loadInventory(file: string): Promise<unknown> {
  return loadJson(file, "inventory");
}

function componentList(inventory: unknown): unknown {
  if (typeof inventory !== "object" || inventory === null) return [];
  return (inventory as { components?: unknown }).components ?? [];
}

// PORT NOTE: --triage carries the full component list and mandated queries so
// --inventory stays exactly the final contract scope.
async function loadTriage(cli: Cli): Promise<{ full: unknown; mandates: unknown }> {
  if (cli.triage === undefined) {
    return { full: componentList(await loadInventory(cli.inventory as string)), mandates: [] };
  }
  const value = await loadJson(path.resolve(cli.triage), "triage");
  if (typeof value !== "object" || value === null) {
    fail(2, "error: triage must be a JSON object");
  }
  const triage = value as { components?: unknown; news_queries?: unknown };
  return {
    full: triage.components ?? [],
    mandates: triage.news_queries ?? [],
  };
}

async function loadStanding(cli: Cli): Promise<unknown> {
  if (cli.standing === undefined) return [];
  const value = await loadJson(path.resolve(cli.standing), "standing");
  if (!Array.isArray(value)) fail(2, "error: standing must be a JSON list");
  return value;
}

async function dryRun(cli: Cli): Promise<void> {
  const runDir = path.resolve(cli.runDir ?? defaultRunDir());
  if (cli.inventory !== undefined) {
    await loadInventory(path.resolve(cli.inventory));
  }
  if (cli.standing !== undefined) {
    await loadStanding(cli);
  }
  if (cli.triage !== undefined) {
    const value = await loadJson(path.resolve(cli.triage), "triage");
    if (typeof value !== "object" || value === null) {
      fail(2, "error: triage must be a JSON object");
    }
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
  const runDir = path.resolve(cli.runDir ?? defaultRunDir());
  const eventsLogPath = cli.eventsLog === undefined ? undefined : path.resolve(cli.eventsLog);
  const reportPath = path.join(runDir, REPORT_FILE);

  try {
    await mkdir(runDir, { recursive: true });
  } catch (error) {
    fail(2, `error: cannot create run directory ${runDir}: ${describe(error)}`);
  }

  // A repair round (--resume) continues an existing session: the agent
  // already holds the scope, standing, and triage context, so only the
  // correction message is sent and the research inputs are not reloaded.
  let prompt: string;
  if (cli.resume === undefined) {
    const inventoryArg = cli.inventory;
    if (inventoryArg === undefined) usageError("--inventory is required");
    const inventoryPath = path.resolve(inventoryArg);
    const inventory = await loadInventory(inventoryPath);
    const triage = await loadTriage(cli);
    const standing = await loadStanding(cli);
    // Absolute path on purpose: the SDK resolves it against the session
    // directory before permission matching, so the workspace-relative edit
    // allow (".state/**") covers it. Do not "fix" this to a relative path.
    prompt = RESEARCH_PROMPT(
      reportPath,
      inventoryPath,
      inventory,
      triage.full,
      standing,
      triage.mandates,
    );
  } else {
    if (cli.message === undefined) usageError("--resume requires --message");
    prompt = cli.message;
  }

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

    let sessionID: string | undefined = cli.resume;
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

    if (cli.resume === undefined) {
      const session = await Promise.race([
        opencode.sessions.create({ agent: AGENT_ID, location: { directory: RUNNER_DIR } }),
        deadline,
      ]);
      sessionID = session.id;
    }

    // V2 prompt returns once the inbox item is admitted; the run continues in
    // the background, so completion comes from the execution event below.
    await Promise.race([
      opencode.sessions.prompt({ sessionID: sessionID!, text: prompt }, { signal: abort.signal }),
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
    // still rejected, so a fabricated report cannot pass on shape alone. A
    // repair round may add no new searches; the validator re-checks evidence
    // over the full events log instead.
    if (searches === 0 && cli.resume === undefined) {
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
        session: sessionID!,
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
