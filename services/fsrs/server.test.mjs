import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

test("MCP schedules a new card, reviews it again, and plans the due queue", async (t) => {
  const server = spawn(process.execPath, ["server.mjs"], {
    cwd: import.meta.dirname,
    env: { ...process.env, FSRS_PORT: "0" },
  });
  const ready = once(server.stdout, "data");
  t.after(() => server.kill());
  const [line] = await ready;
  const port = line.toString().match(/port (\d+)/)[1];
  const endpoint = new URL(`http://127.0.0.1:${port}/mcp`);
  const client = new Client({ name: "test", version: "1.0.0" });
  await client.connect(new StreamableHTTPClientTransport(endpoint));
  t.after(() => client.close());
  const { tools } = await client.listTools();
  assert.deepEqual(tools.map(({ name }) => name), ["schedule_review", "plan_review_session"]);
  const cardId = "00000000-0000-4000-8000-000000000001";
  const otherId = "00000000-0000-4000-8000-000000000002";
  const at = "2026-01-01T10:00:00Z";
  const call = (name, args) => client.callTool({ name, arguments: args });
  const first = { cardId, reviewedAt: at, rating: "Again", previous: null };
  const again = (await call("schedule_review", first)).structuredContent;
  assert.equal(again.algorithm, "FSRS-7");
  assert.equal(again.card.stability, 0.1104);
  assert.equal(again.card.stabilityFast, 0.08832);
  assert.equal(again.card.dueAt, "2026-01-01T10:01:00.000Z");
  assert.deepEqual((await call("schedule_review", first)).structuredContent, again);
  const review = (previous, rating, reviewedAt) => call("schedule_review", {
    cardId, previous, rating, reviewedAt,
  });
  // Reference memory states from fsrs-rs 7.0.0, using the same fractional elapsed days.
  const reference = [
    ["Good", 1, [0.4150226, 10.2696867, 6.1092138]],
    ["Good", 10, [0.7504651, 24.7376442, 6.0504217]],
    ["Again", 10_080, [0.3565135, 0.2852108, 8.5669479]],
    ["Hard", 10, [0.6543657, 6.9245763, 9.0637894]],
    ["Good", 10, [0.9217298, 13.3277435, 8.9754515]],
    ["Easy", 7_200, [2.6528745, 78.0975418, 8.4731808]],
  ];
  let previous = again;
  let clock = Date.parse(at);
  for (const [rating, minutes, expected] of reference) {
    clock += minutes * 60_000;
    const response = await review(previous, rating, new Date(clock).toISOString());
    assert.equal(response.isError ?? false, false);
    previous = response.structuredContent;
    const { stability, stabilityFast, difficulty } = previous.card;
    for (const [index, actual] of [stability, stabilityFast, difficulty].entries()) {
      assert.ok(Math.abs(actual - expected[index]) < 0.0001);
    }
  }
  const good = (await review(again, "Good", again.card.dueAt)).structuredContent;
  assert.equal(good.card.reps, 2);
  assert.equal(good.card.stability, 0.41502251);
  const overdue = (await review(good, "Again", "2026-01-08T10:00:00Z")).structuredContent;
  assert.equal(overdue.card.reps, 3);
  assert.notEqual(overdue.card.stabilityFast, again.card.stabilityFast);
  assert.equal((await review(good, "Hard", at)).isError, true);
  const queue = await call("plan_review_session", {
    cards: [
      { cardId: otherId, dueAt: overdue.card.dueAt },
      { cardId, dueAt: good.card.dueAt },
      { cardId, dueAt: good.card.dueAt },
    ],
    now: good.card.dueAt,
    limit: 1,
  });
  assert.deepEqual(queue.structuredContent, { dueCount: 1, cardIds: [cardId] });
  const backlog = Array.from({ length: 40 }, (_, index) => ({
    cardId: `00000000-0000-4000-8000-${String(index + 1).padStart(12, "0")}`,
    dueAt: new Date(clock + index * 1000).toISOString(),
  }));
  const limited = await call("plan_review_session", {
    cards: backlog.toReversed(),
    now: new Date(clock + 40_000).toISOString(),
    limit: 5,
  });
  assert.equal(limited.structuredContent.dueCount, 40);
  assert.deepEqual(limited.structuredContent.cardIds, backlog.slice(0, 5).map(c => c.cardId));
  assert.equal((await fetch(endpoint, { headers: { Origin: "https://example.test" } })).status, 403);
});
