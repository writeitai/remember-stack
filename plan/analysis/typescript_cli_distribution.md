# TypeScript CLI package and shared behavior

2026-12-01 · Autoboard 655e53c9-496b-4b73-8264-e66171496510

The owner selected TypeScript as the standard CLI next to Python and asked
for the executable in the npm SDK package. Python already owns an argument
grammar, process output and the credential lifecycle. The TypeScript SDK
already owns the equivalent HTTP calls and issuer routing. A second CLI
should use those contracts so it can ship independently of the Python
runtime for ordinary memory and account work.

## Package choice

`npm view remember.dev name version --json` returned HTTP 404 on 2026-12-01.
`@rememberdev/client` also returned 404. A 404 establishes that the name is
not publicly readable at that time. The release account still needs to
prove it can publish. [npm's executable resolution rule](https://docs.npmjs.com/cli/commands/npm-exec/)
lets npm infer the executable of a package with exactly one `bin` entry,
so a scoped package can offer `npx @rememberdev/client` directly.

- Adding one executable to the scoped SDK gives users one installation and
  gives the company one provenance and registry trust setup. Both interfaces
  name the same artifact. SDK imports remain library entry points.
- An unscoped `remember.dev` executable would be shorter and resemble
  `npx readlint.com`, which uses one SDK/CLI/MCP package. An alias package
  would add a second publication chain and allow the CLI and SDK versions
  installed by default to drift.
- An independent `@rememberdev/cli` package would keep SDK installs smaller.
  It adds package bootstrap, version coordination and a second signed
  release for a wrapper over the same client.

## Runtime choice

Generate the command tree from Python's parser and keep Node argument
translation and handlers beside the SDK. Then both executables can run against
one loopback fixture suite that checks flags, request bodies, JSON output and
exit status. An independent hand-edited grammar would allow help and flags
to diverge even with matching SDK routes.

The local harness configurator, doctor and MCP host share Python-specific
configuration and transport logic. Invoking that released tool through
`uvx` retains its existing process and protocol behavior. Porting these
commands would duplicate the harness format migrations, MCP filtering and
Streamable HTTP behavior. Delegating the entire CLI would require Python for
every ordinary ingest, query or account command and lose the value of the
already-tested Node client.

The device flow writes the same local credential and revocation files as
Python. Two independent locks would allow one CLI to replace or revoke the
other's live key. The POSIX CLI uses the same kernel file lock as Python.
Node has no built-in `flock`; the pinned native package includes prebuilt
modules for the supported Linux and macOS release lanes. The CLI loads it
only when mutating credentials or settling a journal. API-key sessions
continue to work with Node on Windows and if a working lock is unavailable.
The alternative of running a helper to acquire the lock would add an
external process or a Python runtime to sign-in. An unrelated credentials
store would strand keys when users move between the two CLIs.
