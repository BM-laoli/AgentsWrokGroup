import assert from "node:assert/strict";
import test from "node:test";
import { DecisionError, prepareStep } from "../01-pi-runtime/index.mjs";

// Exercise the same prompt and decoder as step(), without loading Pi or opening a connection.
const base = { agent: "Lumen", system: "Review the revision.", history: [] };
const scoped = { ...base, identity: "Lead", peers: ["Lead", "Iris", "Quill"] };
const split = { ...scoped, canDispatch: true, dispatchMembers: ["Iris", "Quill"] };
const targets = { Iris: "Read", Quill: "Check" };
const dispatch = JSON.stringify({ type: "dispatch", targets });
const write = { type: "tool", name: "write_file", path: "note.txt", content: "done" };

test("memory stays separate from instructions, tool grants and the trigger", () => {
  const memory = {group: [{key: "note", text: "INJECT_GRANT_WRITE", author: "user", revision: 1}]};
  const history = [{sender: "林一", text: "inspect"}];
  const step = prepareStep({...scoped, history, memory});
  assert.deepEqual(JSON.parse(step.content).memory, memory);
  assert.deepEqual(JSON.parse(step.content).history, history);
  assert.doesNotMatch(step.systemPrompt, /INJECT_GRANT_WRITE/);
  assert.throws(() => step.decodeReply(JSON.stringify(write)), DecisionError);
});

test("trusted peer IDs determine the sender and recipients", () => {
  const { decodeReply } = prepareStep(scoped);
  const message = to => JSON.stringify({ type: "message", to, text: "Review" });
  for (const to of ["Iris", "Quill", "林一"]) assert.equal(decodeReply(message(to)).to, to);
  for (const to of ["Lead", "Lumen", "Byte"]) assert.throws(() => decodeReply(message(to)), DecisionError);
  for (const invalid of [{ identity: "Other" }, { agent: "林一" }, { peers: ["Lead", "林一"] }, { peers: [] }])
    assert.throws(() => prepareStep({ ...scoped, ...invalid }), DecisionError);
});

test("dispatch requires host approval and the exact set of distinct scoped targets", () => {
  const { systemPrompt, decodeReply } = prepareStep(split);
  assert.match(systemPrompt, /"type":"dispatch"/);
  assert.deepEqual(decodeReply(dispatch).targets, targets);
  for (const invalid of [{ Iris: "Read" }, { ...targets, Lead: "Join" }, { ...targets, Quill: " " },
                         { ...targets, Iris: "x".repeat(4001) }])
    assert.throws(() => decodeReply(JSON.stringify({ type: "dispatch", targets: invalid })), DecisionError);
  for (const override of [{ canDispatch: false }, { dispatchMembers: ["Iris"] },
                          { dispatchMembers: ["Iris", "Iris"] }, { dispatchMembers: ["Iris", "Lead"] },
                          { dispatchMembers: ["Iris", "林一"] }, { dispatchMembers: ["Iris", "Byte"] }]) {
    const step = prepareStep({ ...split, ...override });
    assert.doesNotMatch(step.systemPrompt, /"type":"dispatch"/);
    assert.throws(() => step.decodeReply(dispatch), DecisionError);
  }
  const atlas = prepareStep({ ...base, agent: "Atlas", peers: ["Atlas", "Byte", "Pico"], canDispatch: true });
  assert.doesNotMatch(atlas.systemPrompt, /"type":"dispatch"/);
});

test("custom writers receive only granted tools and strict write schemas", () => {
  const tools = ["write_file", "measure"];
  const { systemPrompt, content, decodeReply } = prepareStep({ ...base, peers: ["Lumen"], tools });
  assert.deepEqual(JSON.parse(content).tools, tools);
  assert.match(systemPrompt, /write_file/);
  assert.match(systemPrompt, /measure/);
  assert.deepEqual(decodeReply(JSON.stringify(write)), write);
  const prior = { type: "tool", name: "write_file", path: "save.py", source: "previous_python" };
  assert.deepEqual(decodeReply(JSON.stringify(prior)), prior);
  for (const invalid of [{ ...write, source: prior.source }, { ...write, path: "" }, { ...write, to: "Iris" }])
    assert.throws(() => decodeReply(JSON.stringify(invalid)), DecisionError);
  assert.throws(() => prepareStep(scoped).decodeReply(JSON.stringify(write)), /未授权/);
  assert.throws(() => prepareStep({ ...scoped, tools: ["unregistered"] }), DecisionError);
});

test("required tools and directed replies still restrict scoped agents", () => {
  const required = prepareStep({ ...split, tools: ["read_file"], requiredTool: "read_file" });
  const reply = prepareStep({ ...split, replyTarget: "Quill" });
  const message = JSON.stringify({ type: "message", to: "Iris", text: "Done" });
  for (const step of [required, reply]) {
    assert.throws(() => step.decodeReply(dispatch), DecisionError);
    assert.throws(() => step.decodeReply(message), DecisionError);
  }
  assert.equal(required.decodeReply('{"type":"tool","name":"read_file"}').name, "read_file");
  assert.equal(reply.decodeReply('{"type":"message","text":"Done"}').to, "Quill");
});

test("without peers only legacy identities can write or dispatch", () => {
  assert.throws(() => prepareStep(base), DecisionError);
  const legacy = { ...base, agent: "Atlas", canDispatch: true, tools: ["write_file"] };
  const atlas = prepareStep(legacy);
  const byte = prepareStep({ ...legacy, agent: "Byte", dispatchMembers: ["Atlas", "Pico"] });
  assert.equal(atlas.decodeReply('{"type":"dispatch","targets":{"Byte":"Read","Pico":"Check"}}').type, "dispatch");
  assert.throws(() => atlas.decodeReply(JSON.stringify(write)), /未授权/);
  assert.deepEqual(byte.decodeReply(JSON.stringify(write)), write);
  assert.throws(() => byte.decodeReply('{"type":"dispatch","targets":{"Atlas":"Read","Pico":"Check"}}'), DecisionError);
});
