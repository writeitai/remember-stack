import { spawn } from 'node:child_process';
import { failure } from './output';

export const pythonCommands = new Set(['setup', 'doctor', 'mcp']);

export async function runPythonTool(argv: string[], pythonVersion: string): Promise<number> {
  const child = spawn('uvx', [`remember==${pythonVersion}`, ...argv], { stdio: 'inherit' });
  // For a foreground Ctrl-C, the process group delivers SIGINT to both.
  // Leave the child in charge of its protocol output and exit diagnostic.
  const forward = () => child.kill('SIGINT');
  process.on('SIGINT', forward);
  try {
    return await new Promise((accept, reject) => {
      child.once('error', error => reject((error as NodeJS.ErrnoException).code === 'ENOENT'
        ? failure('command_unavailable', 'This command needs uvx to run the Remember Python tooling.', 'Install uv, then rerun the command.')
        : error));
      child.once('close', (code, signal) => accept(code ?? (signal === 'SIGINT' ? 130 : 1)));
    });
  } finally {
    process.off('SIGINT', forward);
  }
}
