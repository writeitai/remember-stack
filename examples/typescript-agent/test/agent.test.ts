/**
 * Exercises ingest, readiness, resolveEntity, factsContext and citation
 * checks against a fake HTTP client. No engine and no model are called.
 */
import assert from "node:assert/strict";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { Client } from "@rememberdev/client";
import type { RelativeHttpRequest } from "@rememberdev/client";

import { answer, loadNotes } from "../assistant.js";

const DEPLOYMENT = "20000000-0000-4000-8000-000000000001";
const DOC = "30000000-0000-4000-8000-000000000001";
const VERSION_A = "10000000-0000-4000-8000-000000000001";
const VERSION_B = "10000000-0000-4000-8000-000000000002";
const FACT = "40000000-0000-4000-8000-000000000001";
const CLAIM = "50000000-0000-4000-8000-000000000001";
const CHUNK = "60000000-0000-4000-8000-000000000001";
const JOHN = "70000000-0000-4000-8000-000000000001";
const JONATHAN = "70000000-0000-4000-8000-000000000002";

type Call = { method: string; path: string; query: URLSearchParams; body: unknown };

function envelope(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    grain: "fact",
    temporal_scope: {
      mode: "current",
      evaluated_at: "2026-09-17T00:00:00Z",
      believed_at: "2026-09-17T00:00:00Z",
    },
    freshness: { pg_live_ts: "2026-09-17T00:00:00Z" },
    ...extra,
  };
}

function factsBody(): Record<string, unknown> {
  return envelope({
    facts: [
      {
        fact_id: FACT,
        kind: "observation",
        label: "The billing migration goes live in October 2026.",
        evidence_count: 1,
        validity: {
          valid_from: "2026-09-17T00:00:00Z",
          valid_until: null,
          ingested_at: "2026-09-17T00:00:00Z",
          invalidated_at: null,
        },
      },
    ],
    fact_evidence: [
      { fact_kind: "observation", fact_id: FACT, claim_id: CLAIM, stance: "supports" },
    ],
    evidence: [
      {
        claim_id: CLAIM,
        doc_id: DOC,
        chunk_id: CHUNK,
        claim_text: "The migration moves from June to October.",
        source_span: "The migration moves from June to October.",
        char_start: 0,
        char_end: 42,
        is_attributed: true,
        is_current_testimony: true,
        document_title: "2026-09-17-standup.md",
        asserted_at: "2026-09-17T00:00:00Z",
      },
    ],
  });
}

function fakeClient(handler: (call: Call) => Record<string, unknown>): { client: Client; calls: Call[] } {
  const calls: Call[] = [];
  const client = new Client({
    client: {
      async request({ method, path, query, body }: RelativeHttpRequest): Promise<Response> {
        const parsed = typeof body === "string" ? JSON.parse(body) as unknown : null;
        const call = { method, path, query: query ?? new URLSearchParams(), body: parsed };
        calls.push(call);
        return Response.json(handler(call));
      },
    },
  });
  return { client, calls };
}

async function notesFolder(): Promise<string> {
  const folder = await mkdtemp(join(tmpdir(), "remember-ts-agent-"));
  await writeFile(join(folder, "2026-06-02-kickoff.md"), "We go live in June.\n");
  await writeFile(join(folder, "2026-09-17-standup.md"), "The migration moves to October.\n");
  await writeFile(join(folder, "ignore.txt"), "not a note\n");
  return folder;
}

test("load sends each note and waits only for new versions", async () => {
  const folder = await notesFolder();
  const created = new Set([VERSION_A]);
  const { client, calls } = fakeClient((call) => {
    if (call.path === "/ingest") {
      const sourceRef = call.query.get("source_ref");
      const versionId = sourceRef === "2026-06-02-kickoff.md" ? VERSION_A : VERSION_B;
      return {
        deployment_id: DEPLOYMENT,
        doc_id: DOC,
        version_id: versionId,
        content_hash: "abc",
        created: created.has(versionId),
      };
    }
    if (call.path === "/readiness") {
      const ids = (call.body as { version_ids: string[] }).version_ids;
      return {
        ready: true,
        versions: ids.map((versionId) => ({
          version_id: versionId,
          ready: true,
          stages: [{ stage: "claims", status: "succeeded", component_version: "fixture" }],
        })),
        capabilities: {},
      };
    }
    throw new Error(`unexpected ${call.method} ${call.path}`);
  });

  try {
    await loadNotes(client, folder);
  } finally {
    client.close();
  }

  const ingests = calls.filter((call) => call.path === "/ingest");
  assert.deepEqual(
    ingests.map((call) => call.query.get("source_ref")),
    ["2026-06-02-kickoff.md", "2026-09-17-standup.md"],
  );
  assert.equal(ingests[0]?.query.get("source_kind"), "meeting-notes");
  assert.equal(ingests[0]?.query.get("source_modified_at"), "2026-06-02T00:00:00+00:00");
  const waits = calls.filter((call) => call.path === "/readiness");
  assert.equal(waits.length, 1);
  assert.deepEqual((waits[0]?.body as { version_ids: string[] }).version_ids, [VERSION_A]);
});

test("ask resolves one name, recalls facts, and flags an invented citation", async () => {
  const questions: string[] = [];
  const { client, calls } = fakeClient((call) => {
    if (call.path === "/operations/resolve_entity") {
      return envelope({
        entities: [{ entity_id: JOHN, canonical_name: "John", tier: "exact" }],
      });
    }
    if (call.path === "/operations/facts_context") return factsBody();
    throw new Error(`unexpected ${call.path}`);
  });

  try {
    const text = await answer(client, "When does the migration go live?", {
      name: "John",
      askModel: async (question, context) => {
        questions.push(question);
        assert.match(context, /October 2026/);
        assert.match(context, /The migration moves from June to October/);
        return "It goes live in October 2026 [C1]. John decided in May [C9].";
      },
    });
    assert.match(text, /unknown sources C9/);
    assert.match(text, /\[C1\] 2026-09-17-standup\.md: "The migration moves from June to October\."/);
    assert.deepEqual(questions, ["When does the migration go live?"]);
  } finally {
    client.close();
  }

  const resolve = calls.find((call) => call.path === "/operations/resolve_entity");
  assert.deepEqual(resolve?.body, { name: "John" });
  const facts = calls.find((call) => call.path === "/operations/facts_context");
  assert.equal((facts?.body as { query: string }).query, "When does the migration go live?");
  assert.deepEqual((facts?.body as { entity_ids: string[] }).entity_ids, [JOHN]);
});

test("ask stops when a name matches more than one entity", async () => {
  let facts = 0;
  const { client } = fakeClient((call) => {
    if (call.path === "/operations/facts_context") facts += 1;
    return envelope({
      entities: [
        { entity_id: JOHN, canonical_name: "John", tier: "exact" },
        { entity_id: JONATHAN, canonical_name: "Jonathan", tier: "alias" },
      ],
    });
  });
  try {
    const text = await answer(client, "What does John own?", {
      name: "John",
      askModel: async () => {
        throw new Error("model should not be called");
      },
    });
    assert.match(text, /More than one match/);
    assert.match(text, new RegExp(JOHN));
    assert.match(text, /Jonathan/);
    assert.equal(facts, 0);
  } finally {
    client.close();
  }
});

test("ask reports a negative entity resolution and does not recall facts", async () => {
  let facts = 0;
  const { client } = fakeClient((call) => {
    if (call.path === "/operations/facts_context") facts += 1;
    return envelope({
      negative: { kind: "unknown_entity", explanation: "No entity is named Dana." },
    });
  });
  try {
    const text = await answer(client, "What did Dana decide?", {
      name: "Dana",
      askModel: async () => {
        throw new Error("model should not be called");
      },
    });
    assert.match(text, /No match for "Dana"/);
    assert.match(text, /No entity is named Dana/);
    assert.equal(facts, 0);
  } finally {
    client.close();
  }
});

test("ask without a name recalls facts and does not resolve an entity", async () => {
  const { client, calls } = fakeClient((call) => {
    if (call.path === "/operations/facts_context") return factsBody();
    throw new Error(`unexpected ${call.path}`);
  });
  try {
    const text = await answer(client, "When does the migration go live?", {
      askModel: async () => "October 2026 [C1].",
    });
    assert.match(text, /Sources:/);
    assert.equal(calls.some((call) => call.path === "/operations/resolve_entity"), false);
    assert.equal("entity_ids" in (calls[0]?.body as object), false);
  } finally {
    client.close();
  }
});
