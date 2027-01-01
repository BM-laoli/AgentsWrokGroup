import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { json, text } from "node:stream/consumers";
import { once } from "node:events";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const bridge = fileURLToPath(new URL("./bridge.mjs", import.meta.url));
const request = {
  agent: "Byte", system: "按用户的要求协作。",
  history: [{ sender: "林一", text: "@Byte 请检查倒计时" }, { sender: "Byte", text: "检查中" }],
  observations: [{ name: "measure", slept: 60, elapsed: 18, driftSeconds: 42 }], tools: []
};

async function run(t, reply, input = request, status = 200, key = "test-secret") {
  const received = [];
  const server = createServer(async (req, res) => {
    received.push({ url: req.url, auth: req.headers.authorization, body: await json(req) });
    if (status !== 200) {
      res.writeHead(status, { Location: "/blocked" }).end("private-detail test-secret");
      return;
    }
    const content = typeof reply === "string" ? reply : JSON.stringify(reply);
    const choices = [{ index: 0, delta: { role: "assistant", content }, finish_reason: "stop" }];
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.end("data: " + JSON.stringify({ choices }) + "\n\ndata: [DONE]\n\n");
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => server.close());
  const env = {
    ORBIT_API_BASE: `http://127.0.0.1:${server.address().port}/v1/`, ORBIT_API_KEY: key,
    ORBIT_MODEL: "mock", OPENAI_CUSTOM_HEADERS: "Authorization: Bearer ignored", OPENAI_LOG: "debug"
  };
  const child = spawn(process.execPath, [bridge], { env, timeout: 20000 });
  const log = text(child.stdout);
  const errors = text(child.stderr);
  child.stdin.end(JSON.stringify(input));
  const [code] = await once(child, "close");
  assert.equal(await errors, "");
  assert.doesNotMatch(await log, /test-secret|private-detail|ORBIT_/);
  const result = JSON.parse(await log);
  assert.equal(code, result.error ? 1 : 0);
  assert.equal(received.length, 1);
  const [{ url, auth, body }] = received;
  assert.equal(url, "/v1/chat/completions");
  assert.equal(auth, "Bearer " + key);
  assert.equal(body.model, "mock");
  assert.equal(body.stream, true);
  assert.ok(body.messages[0].content.includes(input.system));
  const { agent, history, observations, tools } = input;
  assert.deepEqual(JSON.parse(body.messages[1].content), { agent, history, observations, tools });
  return result;
}

test("分工由模型决定，保留多轮历史和工具结果", async t => {
  const reply = { type: "message", to: "Pico", text: "请核对 @Atlas 提供的 demo。" };
  const tagged = { ...reply, text: "@Pico，" + reply.text };
  assert.deepEqual(await run(t, tagged, request, 200, "demo"), reply);
  assert.ok((await run(t, { ...reply, text: "test-secret" })).error);
});

test("同名角色按当前群的身份编号交接", async t => {
  const scoped = {...request, identity: "B1", peers: ["B1", "B.2"]};
  const msg = {type: "message", to: "B.2", text: "复核"};
  assert.deepEqual(await run(t, {...msg, text: "@B.2 复核"}, scoped), msg);
  for (const to of ["B1", "Byte", "Pico"])
    assert.match((await run(t, {...msg, to}, scoped)).error, /收件人/);
});

test("工具必须授权，只返回参数", async t => {
  const reply = { type: "tool", name: "measure", slept: 60, elapsed: 55 };
  assert.deepEqual(await run(t, reply, { ...request, tools: ["measure"] }), reply);
  assert.match((await run(t, reply)).error, /未授权/);
});

test("拦截自指与无效 JSON，区分重定向、认证、模型与超时错误", async t => {
  const self = { type: "message", to: "Byte", text: "继续" };
  assert.match((await run(t, self)).error, /收件人/);
  assert.match((await run(t, "bad json")).error, /JSON/);
  assert.match((await run(t, null, request, 307)).error, /重定向/);
  assert.match((await run(t, null, request, 401)).error, /401.*API Key/);
  assert.match((await run(t, null, request, 404)).error, /404.*模型名称.*Base URL/);
  assert.match((await run(t, null, request, 504)).error, /超时/);
});
