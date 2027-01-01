import { json } from "node:stream/consumers";

// 此脚本仅用于一次性子进程。禁用 SDK 隐式凭据、代理地址和日志设置。
// Windows DNS resolution needs SystemRoot even in a one-shot child.
for (const name of Object.keys(process.env))
  if (!["ORBIT_API_BASE", "ORBIT_API_KEY", "ORBIT_MODEL", "SYSTEMROOT"].includes(name.toUpperCase()))
    delete process.env[name];

let DecisionError;
try {
  const runtime = await import("./index.mjs");
  DecisionError = runtime.DecisionError;
  const request = await json(process.stdin).catch(() => { throw new DecisionError("stdin 需要一条 JSON"); });
  if (!request || typeof request !== "object") throw new DecisionError("请求必须是 JSON 对象");
  process.stdout.write(JSON.stringify(await runtime.step(request)) + "\n");
} catch (error) {
  process.exitCode = 1;
  const message = DecisionError && error instanceof DecisionError ? error.message : "Pi 调用失败，请检查依赖及输入。";
  process.stdout.write(JSON.stringify({ error: message }) + "\n");
}
