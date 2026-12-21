# remember.dev for Antigravity

A coding agent starts each conversation without knowing what your team decided
last month, or why. [remember.dev](https://remember.dev) keeps those decisions
and notes in a project memory, and this plugin connects Antigravity to it. Your
agent can look up what was decided, check the source and the date it applied,
and save new notes.

It contains two things:

- the connection to `https://remember.dev/mcp`, which gives the agent tools
  for searching and saving through the Model Context Protocol (MCP);
- the `remember` skill, instructions that tell the agent how to search, cite
  its sources and save.

## Install

```bash
agy plugin install https://github.com/writeitai/remember-stack/tree/main/plugins/antigravity
```

Then start `agy`, open `/plugin`, expand `remember-dev` under Installed and
choose **Sign in**. Your browser opens remember.dev, where you approve the
connection and pick which projects the agent may use. No API key goes into a
file.

To check the connection, ask the agent for your project's status. It calls the
`project_status` tool, which reports a project's setup state.

## What to know first

- You need a remember.dev account. Saving and searching can use Credits, the
  prepaid balance that pays for usage; see
  [pricing](https://remember.dev/docs/cloud/pricing).
- You can disconnect at any time under **Settings → Connections** on
  remember.dev.
- The plugin does not point at a self-hosted RememberStack engine. For that,
  run `remember setup`; see
  [Connect your coding agent](https://remember.dev/docs/start/connect-your-agent).
