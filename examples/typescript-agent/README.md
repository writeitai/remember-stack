# Build a memory-backed agent in TypeScript

A Node.js 22 project assistant for a folder of meeting notes. It loads the
notes into RememberStack, waits until new versions are processed, resolves a
person's name when you pass one, recalls facts, and checks citation IDs
before it prints an answer.

The guide is
[`/docs/guides/build-an-agent-typescript`](https://remember.dev/docs/guides/build-an-agent-typescript).
The same assistant in Python is
[`/docs/guides/build-an-agent`](https://remember.dev/docs/guides/build-an-agent).

## Prerequisites

- Node.js 22 or newer.
- `REMEMBER_API_URL` and `REMEMBER_API_KEY`, from the
  [Quickstart](https://remember.dev/docs/start/quickstart).
- `ANTHROPIC_API_KEY` if you keep the included `askModel`. That function is
  the only provider-specific code. Replace it to call another model.

`package.json` pins `@rememberdev/client` at `0.1.13`.

## Usage

```bash
npm install
npx tsc
node dist/assistant.js load notes/
node dist/assistant.js ask --name Dana "When does the billing migration go live, and who decided?"
```

`load` prints `new version` or `unchanged` for each Markdown file and waits
only for new versions. Edit a note and run `load` again. Only that note is
waited on.

`ask --name` calls `resolveEntity`. One match is passed to `factsContext`.
Several matches are printed so you can pick one. Without `--name`, the
question goes straight to `factsContext`.

## Tests

`npm test` runs the loader, readiness wait, entity resolution, fact recall
and citation check against a fake HTTP client. It does not start an engine
or call a model.
