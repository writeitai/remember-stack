import assert from 'node:assert/strict';
import test from 'node:test';
import {
  accountCommands, authCommands, commandPaths, memoryCommands, mountCommands, pythonCommands,
} from '../.test-build/internal.js';

test('each Python client command has exactly one Node executable handler', () => {
  const handlers = [
    ...Object.keys(accountCommands),
    ...Object.keys(authCommands),
    ...Object.keys(memoryCommands),
    ...Object.keys(mountCommands),
    ...pythonCommands,
  ];
  assert.deepEqual(handlers.sort(), commandPaths().sort());
});
