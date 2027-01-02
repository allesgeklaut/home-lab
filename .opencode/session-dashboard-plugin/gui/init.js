"use strict";

// src/shared/format.ts
function formatTokens(value) {
  if (!Number.isFinite(value) || value <= 0) return "0";
  if (value < 1e3) return String(Math.round(value));
  if (value < 1e6) return trim(value / 1e3) + "k";
  if (value < 1e9) return trim(value / 1e6) + "M";
  return trim(value / 1e9) + "B";
}
function formatCost(value) {
  if (!Number.isFinite(value) || value <= 0) return "$0.00";
  if (value < 0.01) return "$" + value.toFixed(4);
  return "$" + value.toFixed(2);
}
function formatPercent(value, digits = 1) {
  if (value === void 0 || !Number.isFinite(value)) return "—";
  return (value * 100).toFixed(digits).replace(/\.0$/, "") + "%";
}
function formatModel(ref, model) {
  if (!ref) return "unknown";
  const variant = ref.variant ? `#${ref.variant}` : "";
  const alias = model && model.modelID && model.modelID !== model.id ? ` → ${model.modelID}` : "";
  return `${ref.providerID}/${ref.id}${variant}${alias}`;
}
function trim(value) {
  return value.toFixed(1).replace(/\.0$/, "");
}

// src/shared/adapt.ts
function adaptSession(info) {
  return {
    id: info.id,
    parentID: info.parentID,
    title: info.title,
    agent: info.agent,
    model: info.model,
    cost: info.cost,
    tokens: info.tokens,
    time: info.time,
    revert: info.revert ? { messageID: info.revert.messageID } : void 0,
    outcome: info.outcome
  };
}
function adaptMessage(message) {
  const value = message;
  return {
    id: value.id,
    type: value.type,
    time: {
      created: value.time.created,
      firstToken: value.time.firstToken,
      streamed: value.time.streamed,
      completed: value.time.completed
    },
    model: value.model,
    tokens: value.tokens,
    cost: value.cost,
    status: value.status
  };
}
function adaptModel(model) {
  return {
    id: model.id,
    modelID: model.modelID,
    providerID: model.providerID,
    name: model.name,
    limit: model.limit,
    variants: model.variants,
    settings: model.settings
  };
}

// src/shared/usage.ts
var emptyTokens = () => ({
  input: 0,
  output: 0,
  reasoning: 0,
  cache: { read: 0, write: 0 }
});
function normalizeTokens(tokens) {
  if (!tokens) return emptyTokens();
  return {
    input: number(tokens.input),
    output: number(tokens.output),
    reasoning: number(tokens.reasoning),
    cache: {
      read: number(tokens.cache?.read),
      write: number(tokens.cache?.write)
    }
  };
}
function promptTokens(tokens) {
  return tokens.input + tokens.cache.read + tokens.cache.write;
}
function totalTokens(tokens) {
  return promptTokens(tokens) + tokens.output + tokens.reasoning;
}
function cacheHitRate(tokens) {
  const prompt = promptTokens(tokens);
  return prompt > 0 ? tokens.cache.read / prompt : void 0;
}
function summarizeUsage(tokens, cost = 0) {
  const normalized = normalizeTokens(tokens);
  return {
    input: normalized.input,
    output: normalized.output,
    reasoning: normalized.reasoning,
    cacheRead: normalized.cache.read,
    cacheWrite: normalized.cache.write,
    prompt: promptTokens(normalized),
    total: totalTokens(normalized),
    cacheHitRate: cacheHitRate(normalized),
    cost: number(cost)
  };
}
function number(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

// src/shared/context.ts
var RESERVE_MIN = 16e3;
var RESERVE_SHARE = 0.15;
function inputWindow(limit) {
  if (!limit) return 0;
  const context = positive(limit.context);
  const input = positive(limit.input);
  if (input && context) return Math.min(input, context);
  return input || context;
}
function bufferTokens(window, buffer) {
  const fallback = Math.max(
    Math.floor(window * RESERVE_SHARE),
    window >= 2 * RESERVE_MIN ? RESERVE_MIN : 0
  );
  if (window <= 0) return 0;
  if (buffer === void 0) return fallback;
  const tokens = typeof buffer === "string" ? Math.round(window * Number.parseFloat(buffer) / 100) : buffer;
  if (Number.isFinite(tokens) && tokens >= 0 && tokens < window) return tokens;
  return fallback;
}
function compactionCeiling(limit, buffer) {
  const window = inputWindow(limit);
  if (window <= 0) return Number.POSITIVE_INFINITY;
  return window - bufferTokens(window, buffer);
}
function lastAssistantWithUsage(messages, boundary) {
  const end = boundaryEnd(messages, boundary);
  if (end === void 0) return void 0;
  const compactionIndex = messages.findLastIndex(
    (message, index) => message.type === "compaction" && message.status === "completed" && index < end
  );
  return messages.findLast(
    (message, index) => message.type === "assistant" && message.tokens !== void 0 && index > compactionIndex && index < end
  );
}
function contextTimeline(messages, boundary, limit = 0) {
  const end = boundaryEnd(messages, boundary);
  if (end === void 0) return { values: [], compactions: [] };
  const segments = [];
  let current = {
    values: [],
    compaction: false
  };
  for (let index = 0; index < end; index += 1) {
    const message = messages[index];
    if (message.type === "compaction" && message.status === "completed") {
      if (current.values.length > 0) {
        segments.push(current);
        current = { values: [], compaction: true };
      } else {
        current.compaction = true;
      }
      continue;
    }
    if (message.type === "assistant" && message.tokens !== void 0) {
      current.values.push(promptTokens(message.tokens));
    }
  }
  if (current.values.length > 0) segments.push(current);
  if (segments.length === 0) return { values: [], compactions: [] };
  const points = [];
  for (const segment of segments) {
    points.push({ value: 0, compaction: segment.compaction });
    for (const value of segment.values) {
      points.push({ value, compaction: false });
    }
  }
  const window = limit > 0 ? points.slice(-limit) : points;
  return {
    values: window.map((point) => point.value),
    compactions: window.flatMap(
      (point, index) => point.compaction ? [index] : []
    )
  };
}
function compactionHistory(messages, boundary) {
  const end = boundaryEnd(messages, boundary);
  if (end === void 0) return { count: 0 };
  const compactions = messages.slice(0, end).filter(
    (message) => message.type === "compaction" && message.status === "completed"
  );
  return {
    count: compactions.length,
    lastAt: compactions[compactions.length - 1]?.time.created
  };
}
function boundaryEnd(messages, boundary) {
  if (!boundary) return messages.length;
  const index = messages.findIndex((message) => message.id === boundary);
  return index === -1 ? void 0 : index;
}
function contextSummary(input) {
  const { limit, messages, boundary, options, model } = input;
  const rawContextLimit = positive(limit?.context);
  const inputLimit = positive(limit?.input);
  const mode = options?.contextLimit ?? "input-window";
  let window = inputWindow(limit);
  let source = inputLimit && rawContextLimit ? "min" : inputLimit ? "input" : rawContextLimit ? "context" : "unknown";
  if (typeof mode === "number" && mode > 0) {
    window = mode;
    source = "override";
  } else if (mode === "context" && rawContextLimit > 0) {
    window = rawContextLimit;
    source = "context";
  }
  const step = lastAssistantWithUsage(messages, boundary);
  const used = step?.tokens ? promptTokens(step.tokens) : 0;
  const ceiling = compactionCeiling(limit, options?.compactionBuffer);
  const compaction = model?.settings?.compaction?.type ?? "summary";
  return {
    used,
    limit: window,
    rawContextLimit,
    inputLimit,
    percent: window > 0 ? used / window : void 0,
    ceiling,
    ceilingPercent: window > 0 && Number.isFinite(ceiling) ? ceiling / window : void 0,
    remaining: Number.isFinite(ceiling) ? Math.max(0, ceiling - used) : void 0,
    compaction,
    source
  };
}
function positive(value) {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
}

// src/shared/speed.ts
function speedSummary(messages, boundary) {
  const end = boundaryEnd(messages, boundary);
  if (end === void 0) return {};
  let generated = 0;
  let generatedMs = 0;
  let prefilled = 0;
  let prefilledMs = 0;
  for (let index = 0; index < end; index += 1) {
    const message = messages[index];
    if (message.type !== "assistant" || message.tokens === void 0) continue;
    const { created, firstToken, streamed } = message.time;
    if (streamed !== void 0) {
      const duration = streamed - (firstToken ?? created);
      const tokens = message.tokens.output + message.tokens.reasoning;
      if (duration > 0 && tokens > 0) {
        generated += tokens;
        generatedMs += duration;
      }
    }
    if (firstToken !== void 0) {
      const duration = firstToken - created;
      const tokens = message.tokens.input + message.tokens.cache.write;
      if (duration > 0) {
        prefilled += tokens;
        prefilledMs += duration;
      }
    }
  }
  return {
    generation: generatedMs > 0 ? generated / (generatedMs / 1e3) : void 0,
    prefill: prefilledMs > 0 ? prefilled / (prefilledMs / 1e3) : void 0
  };
}

// src/shared/sessions.ts
function workingSince(session) {
  const { busy, idle } = session.time;
  if (busy === void 0 || idle !== void 0 && idle > busy) return void 0;
  return busy;
}
function childrenOf(sessions, parentID) {
  return sessions.filter((session) => session.parentID === parentID);
}
function withModel(session, messages) {
  if (session.model) return session;
  const ref = messages.findLast((message) => message.type === "assistant" && message.model)?.model;
  return ref ? { ...session, model: ref } : session;
}
function buildDashboardModel(source) {
  const { options } = source;
  const messages = source.messages(source.session.id);
  const session = withModel(source.session, messages);
  const model = source.model(session.model);
  const subagents = buildSubagentTree(source, session.id);
  const subagentCost = sumCost(subagents);
  const timeline = contextTimeline(messages, session.revert?.messageID);
  return {
    session,
    status: source.status,
    model,
    workingSince: source.status === "running" ? workingSince(session) : void 0,
    usage: summarizeUsage(session.tokens, session.cost),
    subagentCost,
    totalCost: session.cost + subagentCost,
    context: contextSummary({
      limit: model?.limit,
      messages,
      boundary: session.revert?.messageID,
      options,
      model
    }),
    speed: speedSummary(messages, session.revert?.messageID),
    compactions: compactionHistory(messages, session.revert?.messageID),
    history: timeline.values,
    historyCompactions: timeline.compactions,
    subagents,
    runningSubagents: countRunning(subagents),
    updatedAt: Date.now()
  };
}
function buildSubagentTree(source, parentID, depth = 0) {
  const maxDepth = source.options?.maxSubagentDepth ?? 2;
  if (depth >= maxDepth) return [];
  const children = childrenOf(source.sessions, parentID).sort((left, right) => {
    const leftRunning = source.statusOf(left.id) === "running" ? 0 : 1;
    const rightRunning = source.statusOf(right.id) === "running" ? 0 : 1;
    if (leftRunning !== rightRunning) return leftRunning - rightRunning;
    const leftSince = workingSince(left) ?? Number.POSITIVE_INFINITY;
    const rightSince = workingSince(right) ?? Number.POSITIVE_INFINITY;
    if (leftSince !== rightSince) return leftSince - rightSince;
    return right.time.updated - left.time.updated;
  });
  return children.map((child) => {
    const status = source.statusOf(child.id);
    const messages = source.messages(child.id);
    const session = withModel(child, messages);
    const model = source.model(session.model);
    const context = source.options?.showSubagentContext === false ? void 0 : contextSummary({
      limit: model?.limit,
      messages,
      boundary: session.revert?.messageID,
      options: source.options,
      model
    });
    return {
      session,
      status,
      model,
      workingSince: status === "running" ? workingSince(session) : void 0,
      usage: summarizeUsage(session.tokens, session.cost),
      context,
      depth: depth + 1,
      children: depth + 1 < maxDepth ? buildSubagentTree(source, session.id, depth + 1) : []
    };
  });
}
function flattenSubagents(nodes) {
  return nodes.flatMap((node) => [node, ...flattenSubagents(node.children)]);
}
function visibleSubagents(nodes, max = 8) {
  const flat = flattenSubagents(nodes);
  const running = flat.filter((node) => node.status === "running").sort(
    (left, right) => (left.workingSince ?? Number.POSITIVE_INFINITY) - (right.workingSince ?? Number.POSITIVE_INFINITY)
  );
  const idle = flat.filter((node) => node.status !== "running").sort((left, right) => right.session.time.updated - left.session.time.updated);
  const ordered = [...running, ...idle];
  const limit = Number.isFinite(max) ? Math.max(0, Math.floor(max)) : 0;
  const visible = limit > 0 ? ordered.slice(0, limit) : ordered;
  return {
    visible,
    hidden: ordered.length - visible.length,
    total: ordered.length,
    running: running.length
  };
}
function sumCost(nodes) {
  return nodes.reduce((total, node) => total + node.session.cost + sumCost(node.children), 0);
}
function countRunning(nodes) {
  return nodes.reduce(
    (total, node) => total + (node.status === "running" ? 1 : 0) + countRunning(node.children),
    0
  );
}

// src/shared/model.ts
function buildModelFromData(data, sessionID, options) {
  const raw = data.session.get(sessionID);
  if (!raw || !raw.id) return void 0;
  const session = adaptSession(raw);
  const sessions = familySessions(data, sessionID);
  if (!sessions.some((value) => value.id === sessionID)) sessions.push(session);
  const models = /* @__PURE__ */ new Map();
  for (const value of data.location.model.list(raw.location) ?? []) {
    const model = adaptModel(value);
    models.set(modelKey(model.providerID, model.id), model);
  }
  return buildDashboardModel({
    session,
    status: data.session.status(sessionID),
    sessions,
    model: (ref) => ref ? models.get(modelKey(ref.providerID, ref.id)) : void 0,
    statusOf: (id) => data.session.status(id),
    messages: (id) => data.session.message.list(id).map(adaptMessage),
    options
  });
}
function familySessions(data, sessionID) {
  const ids = /* @__PURE__ */ new Set([sessionID, data.session.root(sessionID)]);
  for (const id of data.session.family(sessionID)) ids.add(id);
  return [...ids].map((id) => data.session.get(id)).filter((value) => value !== void 0 && Boolean(value.id)).map(adaptSession);
}
function modelKey(providerID, id) {
  return `${providerID}/${id}`;
}

// src/gui/data.ts
function createData(server, version) {
  const last = /* @__PURE__ */ new Map();
  function read(path) {
    const resource = server.Resource(path, version());
    if (resource.json !== void 0 && resource.json !== null) last.set(path, resource.json);
    return last.get(path);
  }
  const url = (id) => `/api/session/${server.EncodeUri(id)}`;
  const get = (id) => read(url(id))?.data;
  const children = (id) => read(`/api/session?parentID=${server.EncodeUri(id)}&limit=100`)?.data ?? [];
  function root(id) {
    let current = id;
    for (let step = 0; step < 10; step++) {
      const parent = get(current)?.parentID;
      if (!parent) break;
      current = parent;
    }
    return current;
  }
  function family(id) {
    const ids = [];
    let level = [id];
    for (let depth = 0; depth < 4 && level.length > 0; depth++) {
      level = level.flatMap((parent) => children(parent).map((child) => child.id));
      ids.push(...level);
    }
    return ids;
  }
  const source = {
    session: {
      // A child's listing carries the same information as reading it alone.
      get,
      root,
      family,
      status: (id) => read("/api/session/active")?.data?.[id] ? "running" : "idle",
      message: {
        list(id) {
          const page = read(`${url(id)}/message?limit=200&order=desc`);
          return [...page?.data ?? []].reverse();
        }
      }
    },
    location: {
      model: {
        list(location) {
          const query = location?.directory ? `?location[directory]=${server.EncodeUri(location.directory)}` : "";
          return read(`/api/model${query}`)?.data;
        }
      }
    }
  };
  return source;
}

// src/gui/init.cts
var plugin = require("@opencode/plugin");
var ui = require("@opencode/ui");
var CHANGES = /^session\.(created|updated|deleted|renamed|forked|step\.(started|ended|failed)|execution\.|usage\.|compaction\.(ended|failed)|revert\.|model\.|moved)/;
var tone = (ratio = 0) => ratio >= 0.9 ? "danger" : ratio >= 0.75 ? "warning" : "success";
function render(model, max, open) {
  const { context, usage } = model;
  const agents = visibleSubagents(model.subagents, max);
  const weak = (text) => ui.text(text, { color: "text-weak", size: 11, wrap: true });
  const title = (text) => ui.text(text, { color: "text-strong", weight: "semibold" });
  const agent = (node) => ui.col(
    {
      key: node.session.id,
      pad: 8,
      gap: 2,
      ml: (node.depth - 1) * 12,
      radius: 6,
      fill: "surface-2",
      hover: "surface-hover",
      cursor: "pointer",
      focusable: true,
      role: "button",
      label: "Open subagent session",
      onPress: open(node.session.id)
    },
    [
      ui.text(node.session.title || node.session.agent || "subagent", { truncate: true }),
      weak(
        `${node.status === "running" ? "Running · " : ""}${formatModel(node.session.model, node.model)} · ${formatTokens(node.usage.total)} · ${formatCost(node.session.cost)}`
      )
    ]
  );
  return ui.col({ pad: 12, gap: 16, h: "100%", scrollY: true }, [
    ui.col({ gap: 4 }, [
      title("Model"),
      ui.text(formatModel(model.session.model, model.model), { mono: true, wrap: true })
    ]),
    ui.col({ gap: 6 }, [
      title("Context"),
      ui.text(
        `${formatPercent(context.percent, 0)} · ${formatTokens(context.used)} / ` + (context.limit > 0 ? formatTokens(context.limit) : "—"),
        { mono: true }
      ),
      ui.progressBar({ value: context.percent ?? 0, max: 1, tone: tone(context.percent), height: 6 })
    ]),
    ui.col({ gap: 4 }, [
      title("Tokens and cost"),
      ui.text(`${formatTokens(usage.input)} in · ${formatTokens(usage.output)} out`, { mono: true }),
      weak(`cache ${formatTokens(usage.cacheRead)} read, ${formatTokens(usage.cacheWrite)} written`),
      ui.text(formatCost(model.totalCost), { mono: true }),
      model.subagentCost > 0 && weak(`of which subagents ${formatCost(model.subagentCost)}`)
    ]),
    agents.total > 0 && ui.col({ gap: 6 }, [
      title(`Subagents · ${agents.running} running, ${agents.total} total`),
      ...agents.visible.map(agent),
      agents.hidden > 0 && weak(`+${agents.hidden} more`)
    ])
  ]);
}
module.exports = plugin.defineWindow((ctx) => {
  const options = ctx.options;
  const server = ctx.GetService("Server");
  const changed = ctx.CreateSignal();
  let revision = 0;
  const data = createData(server, () => String(revision));
  const build = (sessionID) => buildModelFromData(data, sessionID, options);
  const open = () => ctx.GetService("Layout").OpenPanel("dashboard");
  server.OnEvent("session.").Connect((event) => {
    if (!CHANGES.test(event.type)) return;
    revision++;
    changed.Fire();
  });
  if (options.gui?.panel === false) return;
  ctx.AddPanel({
    id: "dashboard",
    title: "Session dashboard",
    description: "Model, context, tokens, cost, and subagents",
    icon: "monitor",
    width: 360,
    render(view, props) {
      const model = build(props.sessionId);
      if (!model) return ui.col({ pad: 12 }, [ui.text("Waiting for session data…", { color: "text-weak" })]);
      return render(
        model,
        options.maxSubagents ?? 8,
        (sessionID) => view.Handler(() => {
          ctx.GetService("Tabs").Open({ sessionId: sessionID });
        })
      );
    }
  });
  ctx.AddCommand({
    id: "open",
    title: "Open session dashboard",
    group: "Session",
    section: "session",
    bind: "mod+shift+d",
    slash: { name: "dashboard" },
    requiresSession: true,
    run: open
  });
  if (options.gui?.composerPill !== false) {
    ctx.AddComposerPill({
      id: "context",
      order: 20,
      show(props) {
        const model = build(props.sessionId);
        if (!model) return void 0;
        const percent = model.context.percent;
        return {
          label: `${formatPercent(percent, 0)} · ${formatTokens(model.context.used)}`,
          icon: "monitor",
          tone: tone(percent),
          title: `Session dashboard · ${formatCost(model.totalCost)}`
        };
      },
      run: open
    });
  }
});
