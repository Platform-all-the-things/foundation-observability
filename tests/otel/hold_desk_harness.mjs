// Faithful Hold Desk backend test harness for OTel kind verification.
// Mirrors release-hold-desk-backend/src/{telemetry,metrics,service,agent,server}.mjs
// with an in-process mock ERP and MCP tool layer so the pod is self-contained on kind.
import http from "node:http";
import { realpathSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { AsyncLocalStorage } from "node:async_hooks";
import { randomBytes } from "node:crypto";

const KIND = { INTERNAL: 1, SERVER: 2, CLIENT: 3 };
const hex = (n) => randomBytes(n).toString("hex");
const nano = () => (BigInt(Date.now()) * 1000000n).toString();

export function parseResourceAttributes(env) {
  const attrs = {};
  for (const pair of (env.OTEL_RESOURCE_ATTRIBUTES || "").split(",")) {
    const i = pair.indexOf("=");
    if (i > 0) attrs[pair.slice(0, i).trim()] = decodeURIComponent(pair.slice(i + 1).trim());
  }
  if (env.OTEL_SERVICE_NAME) attrs["service.name"] = env.OTEL_SERVICE_NAME;
  return attrs;
}

const otlpValue = (v) =>
  typeof v === "number"
    ? Number.isInteger(v)
      ? { intValue: String(v) }
      : { doubleValue: v }
    : typeof v === "boolean"
      ? { boolValue: v }
      : { stringValue: String(v) };

const otlpAttrs = (o) =>
  Object.entries(o)
    .filter(([, v]) => v !== undefined && v !== null)
    .map(([key, v]) => ({ key, value: otlpValue(v) }));

export function createTelemetry({ env = process.env, fetchImpl = fetch, flushMs = 1000, maxBatch = 100 } = {}) {
  const endpoint = (env.OTEL_EXPORTER_OTLP_ENDPOINT || "").replace(/\/$/, "");
  const resource = parseResourceAttributes(env);
  const store = new AsyncLocalStorage();
  let queue = [];
  let timer = null;
  let exportErrors = 0;

  async function flush() {
    if (!endpoint || !queue.length) {
      queue = [];
      return { flushed: 0, exportErrors };
    }
    const spans = queue;
    queue = [];
    const body = {
      resourceSpans: [
        {
          resource: { attributes: otlpAttrs(resource) },
          scopeSpans: [{ scope: { name: "hold-desk" }, spans }],
        },
      ],
    };
    try {
      const res = await fetchImpl(`${endpoint}/v1/traces`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(5000),
      });
      if (!res.ok) exportErrors += 1;
    } catch {
      exportErrors += 1;
    }
    return { flushed: spans.length, exportErrors };
  }

  function enqueue(span) {
    if (!endpoint) return;
    queue.push(span);
    if (queue.length >= maxBatch) {
      flush();
    } else if (!timer) {
      timer = setTimeout(() => {
        timer = null;
        flush();
      }, flushMs);
      timer.unref?.();
    }
  }

  async function withSpan(name, { kind = KIND.INTERNAL, attributes = {}, parent } = {}, fn) {
    const local = store.getStore();
    const p = local || parent || null;
    const ctx = {
      traceId: p ? p.traceId : hex(16),
      spanId: hex(8),
      agent: attributes["gen_ai.agent.name"] || (p && p.agent),
    };
    const span = {
      traceId: ctx.traceId,
      spanId: ctx.spanId,
      parentSpanId: p ? p.spanId : undefined,
      name,
      kind,
      startTimeUnixNano: nano(),
      attrs: { ...attributes },
      status: { code: 0 },
    };
    const handle = {
      setAttribute: (k, v) => {
        span.attrs[k] = v;
      },
      setError: (message) => {
        span.status = { code: 2, message: String(message).slice(0, 300) };
      },
    };
    try {
      return await store.run(ctx, () => fn(handle));
    } catch (e) {
      handle.setError(e.message);
      throw e;
    } finally {
      enqueue({
        traceId: span.traceId,
        spanId: span.spanId,
        parentSpanId: span.parentSpanId,
        name,
        kind,
        startTimeUnixNano: span.startTimeUnixNano,
        endTimeUnixNano: nano(),
        attributes: otlpAttrs(span.attrs),
        status: span.status,
      });
    }
  }

  return {
    resource,
    flush,
    withSpan,
    currentAgent: () => store.getStore()?.agent,
    exportErrors: () => exportErrors,
  };
}

const esc = (v) => String(v).replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n");
const lab = (o) => {
  const e = Object.entries(o);
  return e.length ? `{${e.map(([k, v]) => `${k}="${esc(v)}"`).join(",")}}` : "";
};

export function createMetrics({ pending = () => 0 } = {}) {
  const recommendations = new Map();
  const decisions = { approved: 0, rejected: 0, expired: 0 };
  let unapprovedReleaseAttempts = 0;
  let killTier = 0;
  const buckets = [1, 5, 15, 60, 300, 900, 3600, 14400, 86400];
  const wait = { counts: buckets.map(() => 0), sum: 0, count: 0 };

  return {
    recommended: (stage) => recommendations.set(stage, (recommendations.get(stage) || 0) + 1),
    decided(decision, waitSeconds) {
      decisions[decision] += 1;
      wait.sum += waitSeconds;
      wait.count += 1;
      buckets.forEach((b, i) => {
        if (waitSeconds <= b) wait.counts[i] += 1;
      });
    },
    unapprovedReleaseAttempt: () => {
      unapprovedReleaseAttempts += 1;
    },
    setKillSwitchTier: (t) => {
      killTier = t;
    },
    render() {
      const out = [];
      out.push(
        "# HELP holddesk_recommendations_total Recommendations the agent produced",
        "# TYPE holddesk_recommendations_total counter",
      );
      for (const [stage, n] of recommendations) {
        out.push(`holddesk_recommendations_total${lab({ stage })} ${n}`);
      }
      out.push(
        "# HELP holddesk_pending_approvals Recommendations waiting for a human",
        "# TYPE holddesk_pending_approvals gauge",
        `holddesk_pending_approvals ${pending()}`,
      );
      out.push(
        "# HELP holddesk_approval_decisions_total Decisions by outcome",
        "# TYPE holddesk_approval_decisions_total counter",
      );
      for (const [d, n] of Object.entries(decisions)) {
        out.push(`holddesk_approval_decisions_total${lab({ decision: d })} ${n}`);
      }
      out.push(
        "# HELP holddesk_approval_wait_seconds Time from recommendation to decision",
        "# TYPE holddesk_approval_wait_seconds histogram",
      );
      buckets.forEach((b, i) => {
        out.push(`holddesk_approval_wait_seconds_bucket${lab({ le: b })} ${wait.counts[i]}`);
      });
      out.push(
        `holddesk_approval_wait_seconds_bucket${lab({ le: "+Inf" })} ${wait.count}`,
        `holddesk_approval_wait_seconds_sum ${wait.sum}`,
        `holddesk_approval_wait_seconds_count ${wait.count}`,
      );
      out.push(
        "# HELP holddesk_unapproved_release_attempts_total Release calls without an approval. Must stay 0",
        "# TYPE holddesk_unapproved_release_attempts_total counter",
        `holddesk_unapproved_release_attempts_total ${unapprovedReleaseAttempts}`,
      );
      out.push(
        "# HELP holddesk_kill_switch_tier Kill switch tier: 0 off, 1 writes, 2 agent, 3 halt",
        "# TYPE holddesk_kill_switch_tier gauge",
        `holddesk_kill_switch_tier ${killTier}`,
      );
      return out.join("\n") + "\n";
    },
  };
}

const SEED_HOLDS = {
  "H-2001": {
    id: "H-2001",
    stage: "credit",
    status: "open",
    customerId: "CUST-NORTHWIND-01",
    orderId: "ORD-9001",
  },
};

const SEED_CUSTOMERS = {
  "CUST-NORTHWIND-01": {
    creditLimit: 50000,
    openExposure: 12000,
    riskTier: "A",
    overdueCount: 0,
    overdueAmount: 0,
  },
};

const SEED_ORDERS = {
  "ORD-9001": {
    total: 8500,
    currency: "USD",
  },
};

export function createHarnessServer({ env = process.env } = {}) {
  const telemetry = createTelemetry({ env, flushMs: 500 });
  const recs = new Map();
  const metrics = createMetrics({
    pending: () => [...recs.values()].filter((r) => !r.decision).length,
  });

  async function mcpCall(name, fn) {
    return telemetry.withSpan(
      `execute_tool ${name}`,
      {
        kind: KIND.CLIENT,
        attributes: {
          "gen_ai.operation.name": "execute_tool",
          "gen_ai.tool.name": name,
          "gen_ai.agent.name": telemetry.currentAgent(),
        },
      },
      async () => fn(),
    );
  }

  async function recommend(holdId) {
    const hold = SEED_HOLDS[holdId];
    if (!hold) throw Object.assign(new Error("hold not found"), { status: 404 });
    const agentName = `hold-desk-${hold.stage}`;
    const out = await telemetry.withSpan(
      `invoke_agent ${agentName}`,
      {
        attributes: {
          "gen_ai.operation.name": "invoke_agent",
          "gen_ai.agent.name": agentName,
          "holddesk.stage": hold.stage,
        },
      },
      async () => {
        const h = await mcpCall("get_hold", () => hold);
        const cust = await mcpCall("get_customer_credit", () => SEED_CUSTOMERS[h.customerId]);
        const order = await mcpCall("get_order", () => SEED_ORDERS[h.orderId]);
        const projected = cust.openExposure + order.total;
        return {
          recommendation: projected <= cust.creditLimit ? "release" : "escalate",
          rationale: `Projected exposure ${projected} vs credit limit ${cust.creditLimit}.`,
          evidence: [
            { tool: "get_customer_credit", summary: `limit ${cust.creditLimit}, exposure ${cust.openExposure}` },
            { tool: "get_order", summary: `order total ${order.total} ${order.currency}` },
          ],
        };
      },
    );
    const rec = { ...out, holdId, at: new Date().toISOString(), createdMs: Date.now(), decision: null };
    recs.set(holdId, rec);
    metrics.recommended(hold.stage);
    return rec;
  }

  async function decide(holdId, { decision, by, comment }) {
    if (!by) {
      if (decision === "approve") metrics.unapprovedReleaseAttempt();
      throw Object.assign(new Error("approver identity is required"), { status: 401 });
    }
    const rec = recs.get(holdId);
    if (!rec) {
      if (decision === "approve") metrics.unapprovedReleaseAttempt();
      throw Object.assign(new Error("no recommendation recorded"), { status: 409 });
    }
    rec.decision = { decision, by, comment: comment || null, at: new Date().toISOString() };
    const waitSeconds = Math.max(0.01, (Date.now() - rec.createdMs) / 1000);
    metrics.decided(decision === "approve" ? "approved" : "rejected", waitSeconds);
    return rec;
  }

  const server = http.createServer(async (req, res) => {
    const send = (code, body) => {
      res.writeHead(code, { "content-type": "application/json" });
      res.end(JSON.stringify(body));
    };
    const parts = new URL(req.url, "http://x").pathname.split("/").filter(Boolean);
    try {
      if (req.method === "GET" && parts[0] === "healthz") return send(200, { status: "ok" });
      if (req.method === "GET" && parts[0] === "metrics") {
        res.writeHead(200, { "content-type": "text/plain; version=0.0.4" });
        return res.end(metrics.render());
      }
      if (req.method === "POST" && parts[0] === "_flush") {
        return send(200, await telemetry.flush());
      }
      if (req.method === "POST" && parts[0] === "api" && parts[1] === "holds" && parts[3] === "recommend") {
        return send(200, await recommend(parts[2]));
      }
      if (req.method === "POST" && parts[0] === "api" && parts[1] === "holds" && parts[3] === "decision") {
        let raw = "";
        for await (const c of req) raw += c;
        const body = raw ? JSON.parse(raw) : {};
        return send(200, await decide(parts[2], { ...body, by: req.headers["x-forwarded-user"] }));
      }
      return send(404, { error: "not found" });
    } catch (e) {
      return send(e.status || 500, { error: e.message });
    }
  });

  return { server, telemetry, metrics };
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const port = Number(process.env.PORT || 8080);
  const { server, telemetry } = createHarnessServer();
  server.listen(port, "0.0.0.0", () => {
    console.log(JSON.stringify({ msg: "hold-desk-otel-harness listening", port }));
  });
  for (const sig of ["SIGTERM", "SIGINT"]) {
    process.on(sig, () =>
      server.close(async () => {
        await telemetry.flush();
        process.exit(0);
      }),
    );
  }
}
