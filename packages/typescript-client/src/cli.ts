#!/usr/bin/env node
import { parseArguments, rootHelp, UsageError, wantsJson } from './cli/arguments';
import { memoryCommands, runMemoryCommand } from './cli/memory';
import { failure, json, report } from './cli/output';
import { version } from './version.generated';

async function main(argv: string[]): Promise<number> {
  const machine = wantsJson(argv);
  let explicitKey: string | undefined;
  try {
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
      if (Object.hasOwn(memoryCommands, args.command)) await runMemoryCommand(args, machine);
      else throw failure('command_unavailable', 'This command has no Node implementation yet.', 'Run the command with uvx remember.');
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
process.once('SIGINT', () => {
  process.exit(report(failure('interrupted', 'Command interrupted.', "Check the operation's outcome before rerunning it.", 130), wantsJson(argv)));
});
process.exitCode = await main(argv);
