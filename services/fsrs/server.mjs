import { createMcpExpressApp } from "@modelcontextprotocol/sdk/server/express.js";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { DefaultScheduler, Rating } from "ts-fsrs";
import { z } from "zod";

const algorithm = "FSRS-7";
const libraryVersion = "6.0.1";
const instant = z.iso.datetime({ offset: true });
const cardId = z.uuid();
const rating = z.enum(["Again", "Hard", "Good", "Easy"]);
const cardSchema = z.strictObject({
  cardId,
  dueAt: instant,
  lastReviewAt: instant,
  stability: z.number().positive(),
  stabilityFast: z.number().positive(),
  difficulty: z.number().min(1).max(10),
  state: z.number().int().min(1).max(3),
  scheduleStatus: z.enum(["learning", "review"]),
  reps: z.number().int().positive(),
  lapses: z.number().int().nonnegative(),
  scheduledDays: z.number().nonnegative(),
  learningStep: z.number().int().nonnegative().optional(),
});
const scheduledCard = z.strictObject({
  algorithm: z.literal(algorithm),
  libraryVersion: z.literal(libraryVersion),
  desiredRetention: z.literal(0.9),
  card: cardSchema,
});
const queueSchema = z.strictObject({ dueCount: z.number().int(), cardIds: z.array(cardId) });
const scheduler = await DefaultScheduler({
  version: algorithm,
  desiredRetention: 0.9,
  enableShortTerm: true,
  learningSteps: ["1m", "10m"],
  relearningSteps: ["10m"],
  enableFuzz: false,
});

function result(data) {
  return { structuredContent: data, content: [{ type: "text", text: JSON.stringify(data) }] };
}

function createServer() {
  const server = new McpServer({ name: "study-assistant-fsrs", version: "1.0.0" });
  server.registerTool("schedule_review", {
    description: "Calculate the next review for one card after a confirmed recall grade. Pass null for a new card and the previous returned state for a reviewed card. The operation has no side effects.",
    inputSchema: z.strictObject({
      cardId,
      previous: scheduledCard.nullable(),
      rating,
      reviewedAt: instant,
    }),
    outputSchema: scheduledCard,
    annotations: { readOnlyHint: true, idempotentHint: true, openWorldHint: false },
  }, ({ cardId, previous, rating, reviewedAt }) => {
    const now = new Date(reviewedAt);
    const prior = previous?.card;
    if (prior && (prior.cardId !== cardId || new Date(prior.lastReviewAt) > now)) {
      throw new Error("Card identity or review time does not match the previous state");
    }
    const card = prior
      ? { ...prior, dueAt: new Date(prior.dueAt), lastReviewAt: new Date(prior.lastReviewAt) }
      : scheduler.newCard({ cardId, now });
    const updated = scheduler.review({ card, now, grade: Rating[rating] }).card;
    return result({
      algorithm,
      libraryVersion,
      desiredRetention: 0.9,
      card: { ...updated, dueAt: updated.dueAt.toISOString(), lastReviewAt: now.toISOString() },
    });
  });
  server.registerTool("plan_review_session", {
    description: "Count eligible cards due by the supplied instant and return the oldest due card IDs for one review session.",
    inputSchema: z.strictObject({
      cards: z.array(z.strictObject({ cardId, dueAt: instant })),
      now: instant,
      limit: z.number().int().min(1).max(20),
    }),
    outputSchema: queueSchema,
    annotations: { readOnlyHint: true, idempotentHint: true, openWorldHint: false },
  }, ({ cards, now, limit }) => {
    const byId = new Map();
    for (const card of cards) {
      const due = Date.parse(card.dueAt);
      if (due <= Date.parse(now) && due < (byId.get(card.cardId) ?? Infinity)) {
        byId.set(card.cardId, due);
      }
    }
    const ordered = [...byId].sort(([keyA, dueA], [keyB, dueB]) =>
      dueA - dueB || keyA.localeCompare(keyB),
    );
    return result({ dueCount: ordered.length, cardIds: ordered.slice(0, limit).map(([id]) => id) });
  });
  return server;
}

// Compose exposes this listener only to peers on the internal scheduler network.
const host = process.env.FSRS_HOST ?? "127.0.0.1";
const app = createMcpExpressApp({
  host,
  allowedHosts: (process.env.FSRS_ALLOWED_HOSTS ?? "localhost,127.0.0.1").split(","),
});
app.get("/health", (_req, res) => res.sendStatus(200));
app.all("/mcp", async (req, res) => {
  // Native MCP clients omit Origin. This endpoint is unavailable to browser origins.
  if (req.headers.origin !== undefined) {
    res.sendStatus(403);
    return;
  }
  if (req.method !== "POST") {
    res.set("Allow", "POST").sendStatus(405);
    return;
  }
  const server = createServer();
  const transport = new StreamableHTTPServerTransport({
    sessionIdGenerator: undefined,
    enableJsonResponse: true,
  });
  res.on("close", () => { void server.close(); });
  try {
    await server.connect(transport);
    await transport.handleRequest(req, res, req.body);
  } catch (error) {
    console.error("MCP request failed", error.name);
    if (!res.headersSent) res.status(500).end();
  }
});
const listener = app.listen(Number(process.env.FSRS_PORT ?? 3000), host, () => {
  console.log(`FSRS MCP listening on port ${listener.address().port}`);
});
