import { test } from "node:test";
import assert from "node:assert/strict";
import { nationalRequest } from "../src/services/nationalApi.js";
const config = { VITE_API_BASE_URL: "https://business.test", VITE_KNOWLEDGE_API_BASE_URL: "https://knowledge.test/" };
const session = { accessToken: "test-token" };
test("guided API uses bearer auth and structured answers, not identity overrides", async () => {
  const result = await nationalRequest("knowledge", "/api/v1/diagnosis/guided", session, { method: "POST", body: { device_id: "AC-07", answers: [{ question_id: "missing_evidence", value: "已补充资料" }] } }, config, async (url, options) => {
    assert.equal(url, "https://knowledge.test/api/v1/diagnosis/guided");
    assert.equal(options.headers.Authorization, "Bearer test-token");
    assert.equal(options.headers["X-Organization-Id"], undefined);
    assert.equal(JSON.parse(options.body).answers[0].question_id, "missing_evidence");
    return new Response(JSON.stringify({ status: "needs_verification" }));
  });
  assert.equal(result.status, "needs_verification");
});
test("version conflict and disabled vision remain explicit errors", async () => {
  for (const [status, body] of [[409, { error: { message: "诊断版本已变化" } }], [503, { detail: "图片识别未配置" }]]) {
    await assert.rejects(nationalRequest("business", "/x", session, {}, config, async () => new Response(JSON.stringify(body), { status })), error => error.status === status && error.message === (body.detail || body.error.message));
  }
});
test("image upload uses FormData without overriding multipart boundary", async () => {
  const body = new FormData(); body.append("file", new Blob(["image"]), "image.png");
  await nationalRequest("knowledge", "/api/v1/images/extract-repair-fields", session, { method: "POST", body }, config, async (_, options) => {
    assert.equal(options.body, body); assert.equal(options.headers["Content-Type"], undefined);
    return new Response(JSON.stringify({ status: "ok", candidates: [] }));
  });
});
test("missing configuration refuses request before transport", async () => {
  await assert.rejects(nationalRequest("knowledge", "/x", session, {}, {}, () => { throw new Error("transport should not run"); }), /服务地址或登录信息缺失/);
});
