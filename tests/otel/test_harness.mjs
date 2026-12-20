import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { createHarnessServer } from "./hold_desk_harness.mjs";

test("harness emits OTLP spans with required attributes and holddesk_* metrics", async () => {
  const received = [];
  const collector = http.createServer(async (req, res) => {
    let raw = "";
    for await (const c of req) raw += c;
    if (req.url === "/v1/traces") received.push(JSON.parse(raw));
    res.writeHead(200, { "content-type": "application/json" });
    res.end("{}");
  });
  await new Promise((r) => collector.listen(0, "127.0.0.1", r));
  const collectorPort = collector.address().port;

  const { server } = createHarnessServer({
    env: {
      OTEL_EXPORTER_OTLP_ENDPOINT: `http://127.0.0.1:${collectorPort}`,
      OTEL_SERVICE_NAME: "hold-desk-backend",
      OTEL_RESOURCE_ATTRIBUTES:
        "service.version=0.1.0,deployment.environment.name=local,org.profile=release,org.owner=platform-foundation,org.repo=release-hold-desk-backend",
    },
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const port = server.address().port;

  try {
    const recRes = await fetch(`http://127.0.0.1:${port}/api/holds/H-2001/recommend`, {
      method: "POST",
    });
    assert.equal(recRes.status, 200);
    const rec = await recRes.json();
    assert.equal(rec.recommendation, "release");

    const decRes = await fetch(`http://127.0.0.1:${port}/api/holds/H-2001/decision`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-user": "casey.lin@example.test",
      },
      body: JSON.stringify({ decision: "approve", comment: "within credit limit" }),
    });
    assert.equal(decRes.status, 200);

    const flushRes = await fetch(`http://127.0.0.1:${port}/_flush`, { method: "POST" });
    assert.equal(flushRes.status, 200);
    const flushBody = await flushRes.json();
    assert.equal(flushBody.exportErrors, 0);
    assert.ok(flushBody.flushed >= 4);

    assert.ok(received.length >= 1, "collector should receive OTLP trace batch");
    const rs = received[0].resourceSpans[0];
    const attrMap = Object.fromEntries(
      rs.resource.attributes.map((a) => [a.key, a.value.stringValue]),
    );
    assert.equal(attrMap["service.name"], "hold-desk-backend");
    assert.equal(attrMap["org.profile"], "release");
    assert.equal(attrMap["org.owner"], "platform-foundation");
    assert.equal(attrMap["org.repo"], "release-hold-desk-backend");

    const spanNames = rs.scopeSpans[0].spans.map((s) => s.name);
    assert.ok(spanNames.includes("invoke_agent hold-desk-credit"));
    assert.ok(spanNames.includes("execute_tool get_hold"));
    assert.ok(spanNames.includes("execute_tool get_customer_credit"));
    assert.ok(spanNames.includes("execute_tool get_order"));

    const metricsRes = await fetch(`http://127.0.0.1:${port}/metrics`);
    assert.equal(metricsRes.status, 200);
    const text = await metricsRes.text();
    assert.match(text, /holddesk_recommendations_total\{stage="credit"\} 1/);
    assert.match(text, /holddesk_approval_decisions_total\{decision="approved"\} 1/);
    assert.match(text, /holddesk_unapproved_release_attempts_total 0/);
  } finally {
    await new Promise((r) => server.close(r));
    await new Promise((r) => collector.close(r));
  }
});
