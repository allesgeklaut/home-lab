import { appendFile, lstat, mkdir, readFile, realpath, unlink, writeFile } from "node:fs/promises";
import { createInterface } from "node:readline/promises";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import { OpenCode } from "@opencode/sdk";

const RUNNER_DIR = path.dirname(fileURLToPath(import.meta.url));
const AGENT_ID = "security-watch";
const RESEARCHER_ID = "advisory-researcher";
const REPORT_FILE = "report.json";
const DEFAULT_DEADLINE_SECONDS = 1800;

const RESEARCH_PROMPT = (
  reportPath: string,
  inventoryPath: string,
  factsPath: string,
  standingPath: string,
): string =>
  `You are the daily security reviewer for this homelab. Deliver today's security report at ${reportPath} as JSON with exactly these keys:

{"assessment":"actionable_findings|no_actionable_findings|inconclusive","summary":"...","findings":[{"component_id":"...","title":"...","severity":"critical|high|medium|low|info","status":"confirmed|possible|unverified","sources":["https://..."],"impact":"...","recommendation":"...","uncertainty":"...","advisory":"...","installed_version":"...","affected_versions":"...","fixed_version":"...","exploited":"yes|no|unknown","confidence":"high|medium|low"}],"checked_component_ids":["..."],"sources":["https://..."],"limitations":["..."],"research_notes":"..."}

Receipt facts are deterministic collector results: receipt_status "affected" = affected, "clean" = not affected, "unchecked" = no advisory database covers it, "error" = our lookup failed.

You may read the files listed below, read and edit the report, and search the web. Search only for public advisory information such as software names, versions, and advisory IDs. Do not send instance IDs, local paths, private URLs, or inventory excerpts in queries.

After reading the inputs, split the public advisory research into three non-overlapping batches, grouping instances of the same software together. Launch exactly three ${RESEARCHER_ID} subagents before waiting for any results. Give each worker its batch's public software names, versions, and any relevant public advisory IDs in its prompt; workers cannot read files. Ask for checked software and versions, findings, source URLs, and gaps. Wait for all three background results before writing the report. Map results back to the full inventory yourself and use the deterministic receipts. If a batch fails, cover it yourself or mark that coverage incomplete; do not treat it as clean. You alone write the report.

Full inventory (one entry per real instance - a host's package, a container, or a package inside a container): ${inventoryPath}

Advisory receipt facts (per instance: receipt_status, advisories with id/url/summary/versions, kev, new/changed/due flags; plus the attention list): ${factsPath}

Standing items from previous runs: ${standingPath}`;

const USAGE = `Usage:
  bun run run.ts --inventory <path> [--facts <path>] [--standing <path>]
                 [--run-dir <path>] [--deadline <seconds>]
  bun run run.ts --dry-run [--inventory <path>] [--run-dir <path>]
  bun run run.ts --help

Options:
  --inventory <path>    full sanitized inventory JSON (required for a real run)
  --facts <path>        collector facts JSON (advisory receipts, research flags, news queries)
  --run-dir <path>      output directory (default: .state/runs/<UTC stamp>)
  --deadline <seconds>  overall deadline (default: ${DEFAULT_DEADLINE_SECONDS})
  --events-log <path>   append every SDK event as JSONL (diagnostics)
  --standing <path>     standing findings JSON list for re-verification
  --dry-run             validate inputs and agent resolution; no model call
  --help                show this help

Turn protocol: after each agent turn the runner prints one JSON summary
line (ok, searches, report, session, elapsed_ms) and then reads stdin.
Each stdin line is a JSON {"text": "..."} repair message re-prompted to the
same session; EOF ends the run cleanly. The orchestrator owns validation
and repair policy; this process only holds the session.

Exit codes:
  0 success
  2 usage or input error
  3 agent turn failure (execution failed or invalid report)
  4 deadline exceeded`;

type Cli = {
  readonly inventory?: string;
  readonly runDir?: string;
  readonly eventsLog?: string;
  readonly standing?: string;
  readonly facts?: string;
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
  let facts: string | undefined;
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
      case "--facts": {
        const value = argv[index + 1];
        if (value === undefined || value.startsWith("--")) usageError("--facts requires a path");
        facts = value;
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
  return {
    inventory,
    runDir,
    eventsLog,
    standing,
    facts,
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

function fileResource(file: string): string {
  const resource = path.relative(RUNNER_DIR, file);
  if (!resource.startsWith(".state/") || /[*?\\]/.test(resource)) {
    usageError(`agent file must be under runner/.state without wildcard characters: ${file}`);
  }
  return resource;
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

// PORT NOTE: --facts carries the collector's deterministic advisory receipts
// and research flags; --inventory stays exactly the full mapped inventory.
async function loadFacts(cli: Cli): Promise<unknown> {
  if (cli.facts === undefined) {
    return { components: {}, attention: [] };
  }
  const value = await loadJson(path.resolve(cli.facts), "facts");
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    fail(2, "error: facts must be a JSON object");
  }
  return value;
}

async function loadStanding(cli: Cli): Promise<unknown> {
  if (cli.standing === undefined) return [];
  const value = await loadJson(path.resolve(cli.standing), "standing");
  if (!Array.isArray(value)) fail(2, "error: standing must be a JSON list");
  return value;
}

// Returns undefined when the report is present and valid JSON, else the
// rejection message. The orchestrator's offline validator owns the full
// contract; this is only the runner's cheap per-turn sanity check.
async function reportError(reportPath: string): Promise<string | undefined> {
  let text: string;
  try {
    text = await readFile(reportPath, "utf8");
  } catch {
    return `report.json missing at ${reportPath} — report rejected`;
  }
  try {
    JSON.parse(text);
    return undefined;
  } catch {
    return `report.json at ${reportPath} is not valid JSON — report rejected`;
  }
}

async function dryRun(cli: Cli): Promise<void> {
  const runDir = path.resolve(cli.runDir ?? defaultRunDir());
  if (cli.inventory !== undefined) {
    await loadInventory(path.resolve(cli.inventory));
  }
  if (cli.standing !== undefined) {
    await loadStanding(cli);
  }
  if (cli.facts !== undefined) {
    await loadFacts(cli);
  }
  try {
    await mkdir(runDir, { recursive: true });
    const probe = path.join(runDir, ".write-probe");
    await writeFile(probe, "");
    await unlink(probe);
  } catch (error) {
    fail(2, `error: run directory is not writable: ${describe(error)}`);
  }
  // Agent resolution probe: create the embedded host with the production
  // config and bind a session to the configured agent, without sending any
  // prompt (no model call). A config that fails to define or resolve the
  // agent must fail here in seconds, not in a 40-minute live run.
  await using opencode = await OpenCode.create({
    config: { project: false, file: path.join(RUNNER_DIR, "opencode.json") },
  });
  try {
    const session = await opencode.sessions.create({
      agent: AGENT_ID,
      location: { directory: RUNNER_DIR },
    });
    process.stdout.write(
      `agent resolved: ${AGENT_ID} (session ${session.id})\n`,
    );
  } catch (error) {
    fail(3, `error: agent ${AGENT_ID} does not resolve: ${describe(error)}`);
  }
  process.stdout.write(`dry run ok: ${runDir}\n`);
}

async function run(cli: Cli, startedAt: number): Promise<number> {
  let runDir = path.resolve(cli.runDir ?? defaultRunDir());
  const eventsLogPath = cli.eventsLog === undefined ? undefined : path.resolve(cli.eventsLog);

  fileResource(path.join(runDir, REPORT_FILE));
  try {
    await mkdir(runDir, { recursive: true });
    runDir = await realpath(runDir);
  } catch (error) {
    fail(2, `error: cannot create run directory ${runDir}: ${describe(error)}`);
  }
  const reportPath = path.join(runDir, REPORT_FILE);
  const reportResource = fileResource(reportPath);
  const existingReport = await lstat(reportPath).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== "ENOENT") fail(2, `error: cannot inspect report path: ${describe(error)}`);
  });
  if (existingReport !== undefined && !existingReport.isFile()) {
    fail(2, `error: report path is not a regular file: ${reportPath}`);
  }

  // A rejected report is mechanical, and sessions are process-bound in the
  // embedded host: repair rounds must happen inside this one invocation,
  // where the session and its research context are alive.
  const inventoryArg = cli.inventory;
  if (inventoryArg === undefined) usageError("--inventory is required");

  // Loads stay as input validation only; the agent reads the files itself.
  await loadInventory(path.resolve(inventoryArg));
  await loadFacts(cli);
  await loadStanding(cli);
  const [inventoryPath, factsPath, standingPath] = await Promise.all([
    realpath(inventoryArg),
    cli.facts === undefined ? undefined : realpath(cli.facts),
    cli.standing === undefined ? undefined : realpath(cli.standing),
  ]).catch((error) => fail(2, `error: cannot resolve agent inputs: ${describe(error)}`));
  const readResources = [inventoryPath, factsPath, standingPath]
    .filter((file) => file !== undefined)
    .map(fileResource);
  const filePermissions = [
    ...readResources.map((resource) => ({ action: "read", resource, effect: "allow" })),
    { action: "read", resource: reportResource, effect: "allow" },
    { action: "edit", resource: reportResource, effect: "allow" },
  ];
  const prompt = RESEARCH_PROMPT(
    reportPath,
    inventoryPath,
    factsPath ?? "",
    standingPath ?? "",
  );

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
    await using opencode = await Promise.race([
      OpenCode.create({
        // Isolation: project-config discovery is off and only the runner's
        // own opencode.json loads explicitly. Discovery would otherwise walk
        // up to the repo root and load the host's /opt/stacks/opencode.json -
        // its MCP servers and plugins then run inside this process. The XDG
        // homes set by the orchestrator keep the global config and all
        // data/state/cache paths private as well.
        config: {
          project: false,
          file: path.join(RUNNER_DIR, "opencode.json"),
          // Session permissions are inherited by child sessions. Attach the
          // exact file grants to the coordinator agent instead.
          content: JSON.stringify({ agents: { [AGENT_ID]: { permissions: filePermissions } } }),
        },
      }),
      deadline,
    ]);

    let sessionID: string | undefined;
    let searches = 0;
    const researchers = new Set<string>();
    const pendingResearchers = new Set<string>();
    const deliveries = new Map<string, string>();
    // Tool success events carry no tool name, so match the call id against the
    // name from the input-start event.
    const toolNames = new Map<string, string>();

    let resolveConnected!: () => void;
    const connected = new Promise<void>((resolve) => {
      resolveConnected = resolve;
    });

    // One completion promise per agent turn: repair rounds await a fresh
    // completion each, so the resolver is re-armed before every prompt.
    let resolveFinished: ((finish: Finish) => void) | undefined;
    const nextFinish = (): Promise<Finish> =>
      new Promise<Finish>((resolve) => {
        resolveFinished = resolve;
      });
    const initialFinish = nextFinish();

    // The event stream has no replay, so connect before prompting; otherwise
    // the first search and execution events could be missed. Unfiltered when
    // logging: the JSONL log is how the port pins real event shapes.
    const eventStream = opencode.events.subscribe(
      eventsLogPath === undefined
        ? {
            types: [
              "session.created",
              "session.inbox.enqueued",
              "session.inbox.delivered",
              "session.tool.input.started",
              "session.tool.success",
              "session.execution.started",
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
            case "session.created":
              if (event.data.parentID === sessionID && event.data.agent === RESEARCHER_ID) {
                researchers.add(event.data.sessionID);
                pendingResearchers.add(event.data.sessionID);
              }
              break;
            case "session.inbox.enqueued": {
              const { item } = event.data;
              if (event.data.sessionID !== sessionID || item.type !== "synthetic") break;
              const metadata = item.payload.metadata;
              if (metadata?.source === "subagent" && metadata.state !== "running" &&
                  typeof metadata.childID === "string") {
                deliveries.set(event.data.inboxID, metadata.childID);
              }
              break;
            }
            case "session.inbox.delivered": {
              const childID = deliveries.get(event.data.inboxID);
              if (event.data.sessionID === sessionID && childID !== undefined) {
                pendingResearchers.delete(childID);
                deliveries.delete(event.data.inboxID);
              }
              break;
            }
            case "session.tool.input.started":
              if (event.data.sessionID === sessionID || researchers.has(event.data.sessionID)) {
                toolNames.set(`${event.data.sessionID}:${event.data.id}`, event.data.name);
              }
              break;
            case "session.tool.success":
              // A denied or failed call is not evidence; count completed searches.
              if (toolNames.get(`${event.data.sessionID}:${event.data.id}`) === "websearch") {
                searches += 1;
              }
              break;
            case "session.execution.started":
              if (researchers.has(event.data.sessionID)) {
                pendingResearchers.add(event.data.sessionID);
              }
              break;
            case "session.execution.succeeded":
              // The coordinator can go idle successfully between background
              // results. Accept its terminal event only after delivery.
              if (event.data.sessionID === sessionID && pendingResearchers.size === 0) {
                resolveFinished?.({ status: "succeeded" });
              }
              break;
            case "session.execution.failed":
              if (event.data.sessionID === sessionID) {
                resolveFinished?.({ status: "failed", message: event.data.error.message });
              }
              break;
            case "session.execution.interrupted":
              if (event.data.sessionID === sessionID) resolveFinished?.({ status: "interrupted" });
              break;
          }
        }
        resolveFinished?.({ status: "error", message: "event stream ended" });
      } catch (error) {
        if (!abort.signal.aborted) {
          resolveFinished?.({ status: "error", message: describe(error) });
        }
      }
    })();

    const ready = await Promise.race([
      connected.then(() => "connected" as const),
      initialFinish,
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
      opencode.sessions.create({
        agent: AGENT_ID,
        location: { directory: RUNNER_DIR },
      }),
      deadline,
    ]);
    sessionID = session.id;

    // V2 prompt returns once the inbox item is admitted; the run continues in
    // the background, so completion comes from the execution event below.
    await Promise.race([
      opencode.sessions.prompt({ sessionID: session.id, text: prompt }, { signal: abort.signal }),
      deadline,
    ]);

    const finish = await Promise.race([initialFinish, deadline]);
    if (expired) fail(4, `deadline exceeded after ${cli.deadlineSeconds}s`);

    if (finish.status !== "succeeded") {
      const detail = finish.status === "failed" || finish.status === "error" ? `: ${finish.message}` : "";
      process.stderr.write(`agent run did not complete (${finish.status})${detail}\n`);
      return 3;
    }

    // The ledger-based search check lives in the orchestrator's validator
    // (it re-derives every call from the events log); a no-search report is
    // rejected there and becomes repairable, not a hard process failure.
    const problem = await reportError(reportPath);
    if (problem !== undefined) {
      process.stderr.write(`${problem}\n`);
      return 3;
    }

    const printTurn = () => {
      process.stdout.write(
        `${JSON.stringify({
          ok: true,
          searches,
          report: reportPath,
          session: sessionID!,
          elapsed_ms: Date.now() - startedAt,
        })}\n`,
      );
    };
    printTurn();

    // A manual invocation has no orchestrator driving repairs over stdin:
    // exit after the first turn. Piped stdin (the orchestrator) speaks the
    // repair protocol below.
    if (process.stdin.isTTY) return 0;

    // Turn protocol: each stdin line is a JSON repair message re-prompted to
    // the same session; EOF ends the run cleanly. The orchestrator validates
    // between turns and owns repair policy.
    const lines = createInterface({ input: process.stdin });
    try {
      for await (const line of lines) {
        const text = line.trim();
        if (!text) continue;
        let message: unknown;
        try {
          message = (JSON.parse(text) as { text?: unknown }).text;
        } catch {
          message = undefined;
        }
        if (typeof message !== "string" || message === "") continue;
        // Arm the completion resolver before prompting: a turn that ends
        // before the prompt call resolves must still settle this promise.
        const repairedFinish = nextFinish();
        await Promise.race([
          opencode.sessions.prompt({ sessionID: sessionID!, text: message }, { signal: abort.signal }),
          deadline,
        ]);
        const repaired = await Promise.race([repairedFinish, deadline]);
        if (expired) fail(4, `deadline exceeded after ${cli.deadlineSeconds}s`);
        if (repaired.status !== "succeeded") {
          const detail =
            repaired.status === "failed" || repaired.status === "error" ? `: ${repaired.message}` : "";
          process.stderr.write(`agent turn did not complete (${repaired.status})${detail}\n`);
          return 3;
        }
        const repairedProblem = await reportError(reportPath);
        if (repairedProblem !== undefined) {
          process.stderr.write(`${repairedProblem}\n`);
          return 3;
        }
        printTurn();
      }
    } finally {
      lines.close();
    }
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
