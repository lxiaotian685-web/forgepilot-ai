import { test } from "node:test";
import assert from "node:assert/strict";
import { createInspectionBatch } from "../src/services/api.js";
import { reportText } from "../src/services/diagnosisReport.js";

test("inspection sends one atomic request and strips client authority fields", async () => {
  let calls = 0;
  const rows = ["temperature", "vibration"].map(name => ({ name, value: 2, unit: name === "temperature" ? "°C" : "mm/s", recordedAt: "2026-12-12T01:00:00Z", sourceRef: "人工巡检：轴承", source: "manual", isAuthoritative: true }));
  await createInspectionBatch("AC/07", rows, "token", async (url, opts) => {
    calls++; assert.match(url, /AC%2F07\/parameters\/batch$/);
    const body = JSON.parse(opts.body);
    assert.equal(body.items.length, 2); assert.equal(body.sourceRef, rows[0].sourceRef);
    assert.deepEqual(Object.keys(body.items[0]), ["name", "value", "unit"]);
    return new Response(JSON.stringify({ items: [], total: 2 }), { status: 201 });
  }, "https://example.test");
  assert.equal(calls, 1);
});

test("conflicts do not fall back to partial writes or automatic retries", async () => {
  let calls = 0;
  await assert.rejects(createInspectionBatch("AC-07", [{ name: "vibration", value: 1 }], "token", async () => { calls++; return new Response("", { status: 409 }); }, "https://example.test"), /表单已保留/);
  assert.equal(calls, 1);
});

test("report retains unknown page, evidence version and unfinished verification", () => {
  const text = reportText({ deviceId: "AC-07", question: "异响", result: { status: "ok", answer: "待核验", is_mock: true, statements: [{ type: "pending", text: "复测振动" }], sources: [{ title: "说明书", version: "2", page: null, id: "e1", snippet: "原文" }] } });
  assert.match(text, /页码未知/); assert.match(text, /版本 2/); assert.match(text, /复测振动/); assert.match(text, /演示或降级/);
});
