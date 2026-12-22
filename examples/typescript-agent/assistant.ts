/**
 * Project assistant: answers questions from meeting notes, with citations.
 *
 * `load` sends a folder of Markdown notes. `ask` resolves an optional person
 * name, recalls facts, and checks the model's citation IDs before printing.
 */
import { readdir, stat } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

import { Client, MemoryApiError, TimeoutError } from "@rememberdev/client";

const MODEL = "claude-sonnet-5"; // replace with the model you use
const SOURCE_KIND = "meeting-notes";

const SYSTEM_PROMPT = `You are the billing migration team's project assistant. You answer only
from the memory context in the user's message; do not fill gaps from
general knowledge.

- "Facts" are what the memory holds true. "Source passages" are what
  people said. Never present a passage as an established fact.
- Cite every statement with the IDs in square brackets, such as [C3].
  Use only IDs that appear in the context.
- If the context says nothing is known, say you do not know. If a list is
  marked incomplete, say the answer may be incomplete.
- If facts contradict each other, give both sides with their citations.
- A fact's validity is when it was true; "said on" is when someone said
  it. Do not mix them.
`;

type FactEnvelope = Awaited<ReturnType<Client["factsContext"]>>;
type Claim = NonNullable<FactEnvelope["evidence"]>[number];
type AskModel = (question: string, context: string) => Promise<string>;

export type PreparedAnswer =
  | { kind: "stop"; text: string }
  | { kind: "ready"; context: string; citations: Map<string, Claim> };

/** Meeting date from a 'YYYY-MM-DD-*.md' name, else the file's mtime. */
export function meetingTime(name: string, mtime: Date): Date {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(name);
  if (!match) return mtime;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  return new Date(Date.UTC(year, month - 1, day));
}

/** Send every note; wait only for the ones that are new or changed. */
export async function loadNotes(client: Client, folder: string): Promise<void> {
  const pending: string[] = [];
  const names = (await readdir(folder)).filter((name) => name.endsWith(".md")).sort();
  for (const name of names) {
    const path = join(folder, name);
    const file = await stat(path);
    const version = await client.ingest({
      source: path,
      sourceKind: SOURCE_KIND,
      sourceRef: name,
      sourceModifiedAt: meetingTime(name, file.mtime),
    });
    console.log(`${name}: ${version.created ? "new version" : "unchanged"}`);
    if (version.created) pending.push(version.version_id);
  }

  if (pending.length === 0) {
    console.log("Nothing new to process.");
    return;
  }
  console.log(`Waiting for ${pending.length} version(s); this takes minutes...`);
  for (let start = 0; start < pending.length; start += 1000) {
    await client.waitForReadiness({
      versionIds: pending.slice(start, start + 1000),
      timeoutMs: 3_600_000,
    });
  }
  console.log("Ready.");
}

/** Render facts and passages with short citation IDs. */
export function renderFacts(envelope: FactEnvelope): { text: string; citations: Map<string, Claim> } {
  const citations = new Map<string, Claim>();
  const claims = envelope.evidence ?? [];
  const byId = new Map(claims.map((claim) => [claim.claim_id, claim]));

  function cite(claim: Claim): string {
    for (const [key, known] of citations) {
      if (known.claim_id === claim.claim_id) return key;
    }
    const key = `C${citations.size + 1}`;
    citations.set(key, claim);
    return key;
  }

  const lines = ["## Facts the memory holds"];
  if (envelope.negative) {
    lines.push(`(none: ${envelope.negative.kind}; ${envelope.negative.explanation})`);
  }
  for (const fact of envelope.facts ?? []) {
    const validFrom = fact.validity.valid_from?.slice(0, 10);
    let when = validFrom ? `valid from ${validFrom}` : "validity unknown";
    const validUntil = fact.validity.valid_until?.slice(0, 10);
    if (validUntil) when += ` until ${validUntil}`;
    const notes: string[] = [];
    const rivals = fact.contradiction?.co_members?.map((member) => member.label) ?? [];
    if (fact.contradiction) {
      notes.push(rivals.length ? `contradicted by: ${rivals.join("; ")}` : "contradicted");
    }
    if (fact.support === "withdrawn") notes.push("support withdrawn, unconfirmed");
    const refs = (envelope.fact_evidence ?? []).flatMap((link) => {
      if (link.fact_id !== fact.fact_id) return [];
      const claim = byId.get(link.claim_id);
      return claim ? [cite(claim)] : [];
    });
    const extra = notes.length ? `; ${notes.join("; ")}` : "";
    const cited = refs.length ? ` [${refs.join(", ")}]` : "";
    lines.push(`- ${fact.label} (${when}${extra})${cited}`);
  }
  if (envelope.truncation?.truncated) lines.push("(This list of facts is incomplete.)");

  lines.push("", "## Source passages");
  for (const claim of claims) {
    const when = claim.asserted_at ? claim.asserted_at.slice(0, 10) : "undated";
    const title = claim.document_title || claim.doc_id;
    lines.push(`- [${cite(claim)}] ${title}, said on ${when}: "${claim.source_span}"`);
  }
  for (const total of envelope.evidence_totals ?? []) {
    if (total.returned < total.total) {
      lines.push(`(${total.total - total.returned} more ${total.stance} claims not shown)`);
    }
  }
  return { text: lines.join("\n"), citations };
}

/** Citation IDs in `reply` that were not in the context sent to the model. */
export function checkCitations(reply: string, citations: ReadonlyMap<string, Claim>): string[] {
  const used = citedIds(reply);
  return used.filter((key) => !citations.has(key));
}

/** Append a warning for invented IDs and a sources list for real ones. */
export function formatAnswer(reply: string, citations: ReadonlyMap<string, Claim>): string {
  const invented = checkCitations(reply, citations);
  let text = reply;
  if (invented.length) {
    text += `\n\n(Warning: the model cited unknown sources ${invented.join(", ")}.)`;
  }
  const sources = ["", "Sources:"];
  for (const key of citedIds(reply)) {
    const claim = citations.get(key);
    if (!claim) continue;
    const title = claim.document_title || claim.doc_id;
    sources.push(`  [${key}] ${title}: "${claim.source_span}"`);
  }
  return sources.length > 2 ? `${text}\n${sources.join("\n")}` : text;
}

/**
 * Resolve `name` when it is set, then load facts for `question`.
 * Several matches stop here so the caller can pick one.
 */
export async function prepareAnswer(
  client: Client,
  question: string,
  name?: string,
): Promise<PreparedAnswer> {
  let entityIds: string[] | undefined;
  if (name) {
    const resolved = await client.resolveEntity({ name });
    if (resolved.negative) {
      return {
        kind: "stop",
        text: `No match for "${name}": ${resolved.negative.explanation}`,
      };
    }
    const entities = resolved.entities ?? [];
    if (entities.length !== 1) {
      if (entities.length === 0) return { kind: "stop", text: `No match for "${name}".` };
      const lines = [`More than one match for "${name}". Ask again with the one you mean.`];
      for (const entity of entities) {
        lines.push(`  ${entity.entity_id} ${entity.canonical_name} (${entity.tier})`);
      }
      return { kind: "stop", text: lines.join("\n") };
    }
    entityIds = [entities[0]!.entity_id];
  }

  const envelope = await client.factsContext({
    query: question,
    ...(entityIds ? { entityIds } : {}),
  });
  const rendered = renderFacts(envelope);
  return { kind: "ready", context: rendered.text, citations: rendered.citations };
}

/** Recall facts and check the model's citations before returning the answer. */
export async function answer(
  client: Client,
  question: string,
  options: { name?: string; askModel?: AskModel } = {},
): Promise<string> {
  const prepared = await prepareAnswer(client, question, options.name);
  if (prepared.kind === "stop") return prepared.text;
  const reply = await (options.askModel ?? askModel)(question, prepared.context);
  return formatAnswer(reply, prepared.citations);
}

/** The only provider-specific code: send context and question, get text. */
export async function askModel(question: string, context: string): Promise<string> {
  const apiKey = process.env.ANTHROPIC_API_KEY;
  if (!apiKey) throw new Error("Set ANTHROPIC_API_KEY. askModel is the only provider-specific function.");
  const response = await fetch("https://api.anthropic.com/v1/messages", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-api-key": apiKey,
      "anthropic-version": "2023-06-01",
    },
    body: JSON.stringify({
      model: MODEL,
      max_tokens: 1024,
      system: SYSTEM_PROMPT,
      messages: [
        {
          role: "user",
          content: `<memory>\n${context}\n</memory>\n\nQuestion: ${question}`,
        },
      ],
    }),
  });
  if (!response.ok) throw new Error(`model request failed: ${response.status}`);
  const body = (await response.json()) as { content?: Array<{ type?: string; text?: string }> };
  return (body.content ?? [])
    .filter((block) => block.type === "text" && block.text)
    .map((block) => block.text ?? "")
    .join("");
}

type Parsed =
  | { command: "load"; folder: string }
  | { command: "ask"; question: string; name?: string };

function parseArgs(argv: string[]): Parsed {
  const [command, ...rest] = argv;
  if (command === "load") {
    if (rest.length !== 1 || !rest[0]) {
      throw new Error("usage: node dist/assistant.js load <folder>");
    }
    return { command, folder: rest[0] };
  }
  if (command === "ask") {
    let name: string | undefined;
    const parts: string[] = [];
    for (let index = 0; index < rest.length; index += 1) {
      const part = rest[index]!;
      if (part === "--name") {
        name = rest[index + 1];
        if (!name) throw new Error("usage: node dist/assistant.js ask [--name <person>] <question>");
        index += 1;
        continue;
      }
      parts.push(part);
    }
    const question = parts.join(" ").trim();
    if (!question) throw new Error("usage: node dist/assistant.js ask [--name <person>] <question>");
    return { command, question, name };
  }
  throw new Error("usage: node dist/assistant.js load <folder> | ask [--name <person>] <question>");
}

function citedIds(reply: string): string[] {
  const found = [...reply.matchAll(/\[?(C\d+)\]?/g)].map((match) => match[1]!);
  return [...new Set(found)].sort((left, right) => Number(left.slice(1)) - Number(right.slice(1)));
}

/** CLI entry. Returns a process status code. */
export async function main(argv: string[]): Promise<number> {
  let parsed: Parsed;
  try {
    parsed = parseArgs(argv);
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    return 2;
  }

  const client = Client.fromEnv();
  try {
    if (parsed.command === "load") {
      await loadNotes(client, parsed.folder);
    } else {
      console.log(await answer(client, parsed.question, { name: parsed.name }));
    }
    return 0;
  } catch (error) {
    if (error instanceof MemoryApiError) {
      console.error(`memory error: ${error.statusCode} ${error.detail}`);
      return 1;
    }
    if (error instanceof TimeoutError) {
      console.error(`still processing: ${error.message}`);
      return 1;
    }
    throw error;
  } finally {
    client.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = await main(process.argv.slice(2));
}
