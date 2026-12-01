#!/usr/bin/env node
import { nodeHttp, type HttpTransport } from './http';
import { accountCommands, runAccountCommand } from './cli/account';
import { authCommands, recoverSignIn } from './cli/auth';
import { mountCommands } from './cli/mount';
import { type Arguments, parseArguments, rootHelp, UsageError, wantsJson } from './cli/arguments';
import { memoryCommands, runMemoryCommand } from './cli/memory';
import { failure, json, report } from './cli/output';
import { pythonCommands, runPythonTool } from './cli/python-tools';
import rawGrammar from './cli/grammar.generated.json';
import { version } from './version.generated';

type IssuerCommand = (args: Arguments, http: HttpTransport, machine: boolean) => Promise<void>;
const issuerCommands: Readonly<Record<string, IssuerCommand>> = { ...authCommands, ...mountCommands };

async function main(argv: string[]): Promise<number> {
  const machine = wantsJson(argv);
  let explicitKey: string | undefined;
  try {
    await recoverSignIn();
    if (argv.find(arg => arg !== '--json') === 'ops') {
      throw failure('command_unavailable', "'remember ops' runs inside the engine container",
        "Run 'docker compose exec api remember ops inspect --deployment <id>' there, or use 'remember operations list|run' from a client.");
    }
    const parsed = parseArguments(argv);
    if (parsed.kind === 'help') process.stdout.write(parsed.text + '\n');
    else if (parsed.kind === 'version') {
      if (machine) json({ version });
      else process.stdout.write(`remember ${version}\n`);
    } else {
      const { args } = parsed;
      explicitKey = args.get('api_key');
      if (pythonCommands.has(args.command)) {
        process.off('SIGINT', interrupt);
        try {
          return await runPythonTool(argv, rawGrammar.pythonVersion);
        } finally {
          process.on('SIGINT', interrupt);
        }
      }
      if (Object.hasOwn(memoryCommands, args.command)) await runMemoryCommand(args, machine);
      else if (Object.hasOwn(accountCommands, args.command) || Object.hasOwn(issuerCommands, args.command)) {
        const { transport, close } = nodeHttp();
        try {
          if (Object.hasOwn(issuerCommands, args.command)) await issuerCommands[args.command]!(args, transport, machine);
          else await runAccountCommand(args, transport, machine);
        } finally {
          close();
        }
      } else throw failure('command_unavailable', 'The installed executable has no handler for this command.', 'Update the installed client.');
    }
    return 0;
  } catch (error) {
    if (!machine && error instanceof UsageError && error.message === 'A command is required.') {
      process.stdout.write(rootHelp() + '\n');
    }
    return report(error, machine, explicitKey);
  }
}

const argv = process.argv.slice(2);
function interrupt(): never {
  process.exit(report(failure('interrupted', 'Command interrupted.', "Check the operation's outcome before rerunning it.", 130), wantsJson(argv)));
}
process.on('SIGINT', interrupt);
process.exitCode = await main(argv);
