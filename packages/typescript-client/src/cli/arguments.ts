import type { JsonValue } from '../generated';
import { parseJson } from '../json';
import { OFFSET_REQUIRED, utcTimestamp } from '../timestamps';
import { validateModel } from '../validation';
import rawGrammar from './grammar.generated.json';

type ValueType = 'integer' | 'number' | 'uuid' | 'layers' | 'timestamp' | 'json';
interface Argument {
  name: string;
  flags: string[];
  mode: 'value' | 'append' | 'constant' | 'help' | 'version';
  type?: ValueType;
  nargs?: '?' | '+';
  required?: boolean;
  default?: JsonValue;
  constant?: JsonValue;
  choices?: JsonValue[];
  metavar?: string;
  help?: string;
}

interface Parser {
  summary?: string;
  description?: string;
  epilog?: string;
  actions: Argument[];
  subcommandDestination?: string;
  children?: Record<string, Parser>;
  groups?: { required: boolean; flags: string[] }[];
}

const grammar = rawGrammar as Parser;
export class UsageError extends Error {}

export class Arguments {
  constructor(
    readonly command: string,
    private readonly values: Record<string, JsonValue>,
  ) {}

  // The generated grammar sets the type and requiredness of every argument.
  get<T>(name: string): T {
    return this.values[name] as T;
  }
}

type Parsed =
  | { kind: 'command'; args: Arguments }
  | { kind: 'help'; text: string }
  | { kind: 'version' };

function argumentLabel(action: Argument): string {
  return action.flags.join('/') || action.metavar || action.name;
}

function formatHelp(parser: Parser, path: string): string {
  const options = parser.actions.filter(action => action.flags.length);
  const positionals = parser.actions.filter(action => !action.flags.length);
  const commands = Object.entries(parser.children ?? {});
  const format = (action: Argument) => {
    const value = action.choices ? `{${action.choices.join(',')}}` : action.metavar ?? action.name.toUpperCase();
    return action.flags.length
      ? action.flags.join(', ') + (['value', 'append'].includes(action.mode) ? ` ${value}` : '')
      : value + (action.nargs === '+' ? ' ...' : '');
  };
  const usage = [path, '[options]', ...positionals.map(action => {
    const label = format(action);
    return action.required ? label : `[${label}]`;
  }), ...(commands.length ? ['<command>'] : [])].join(' ');
  return [
    `usage: ${usage}`,
    parser.description ?? parser.summary,
    commands.length ? 'commands:\n' + commands.map(([name, child]) => `  ${name.padEnd(24)} ${child.summary ?? ''}`).join('\n') : undefined,
    positionals.length ? 'arguments:\n' + positionals.map(action => `  ${format(action)}  ${action.help ?? ''}`.trimEnd()).join('\n') : undefined,
    'options:\n' + options.map(action => `  ${format(action)}  ${action.help ?? ''}`.trimEnd()).join('\n'),
    parser.epilog,
  ].filter(Boolean).join('\n\n');
}

function normalizeUuid(value: string): string {
  const digits = value.replace(/^urn:uuid:/, '').replace(/^\{|\}$/g, '').replaceAll('-', '');
  if (!/^[\da-f]{32}$/i.test(digits)) throw new Error('invalid UUID');
  return [digits.slice(0, 8), digits.slice(8, 12), digits.slice(12, 16), digits.slice(16, 20), digits.slice(20)].join('-').toLowerCase();
}

function jsonArgument(action: Argument, raw: string): JsonValue {
  const value = parseJson({ text: raw });
  if (action.name === 'periods') {
    if (!Array.isArray(value)) throw new Error('expected an array');
    return value.map(period => validateModel<JsonValue>({ name: 'EffectivePeriodInput', value: period }));
  }
  return validateModel<JsonValue>({ name: action.name === 'time' ? 'ReadTime' : 'DocumentSearchFilters', value });
}

function convert(action: Argument, raw: string, path: string): JsonValue {
  const label = argumentLabel(action);
  try {
    let value: JsonValue = raw;
    switch (action.type) {
      case 'integer':
        if (!/^[+-]?\d(?:_?\d)*$/.test(raw.trim())) throw new Error('invalid integer');
        value = Number(raw.replaceAll('_', ''));
        if (!Number.isSafeInteger(value)) throw new Error('integer outside safe range');
        break;
      case 'number': {
        const numeric = raw.trim();
        if (/^[+-]?(?:inf(?:inity)?|nan)$/i.test(numeric)) {
          value = /nan$/i.test(numeric) ? NaN : numeric.startsWith('-') ? -Infinity : Infinity;
          break;
        }
        if (!/^[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:e[+-]?\d(?:_?\d)*)?$/i.test(numeric)) {
          throw new Error('invalid number');
        }
        value = Number(numeric.replaceAll('_', ''));
        break;
      }
      case 'uuid':
        value = normalizeUuid(raw);
        break;
      case 'layers': {
        const layers = raw.split(',').map(layer => layer.trim()).filter(Boolean);
        if (!layers.length || layers.some(layer => !['sources', 'claims', 'facts'].includes(layer))) throw new Error('invalid layers');
        value = layers;
        break;
      }
      case 'timestamp':
        if (/^\d{4}-\d{2}-\d{2}$/.test(raw) && Number.isFinite(Date.parse(raw))) {
          throw new Error(OFFSET_REQUIRED);
        }
        value = utcTimestamp({ value: raw, field: label });
        break;
      case 'json':
        value = jsonArgument(action, raw);
        break;
    }
    if (action.choices && !action.choices.includes(value)) throw new Error('invalid choice');
    return value;
  } catch (error) {
    if (error instanceof Error && error.message.includes(OFFSET_REQUIRED)) {
      throw new UsageError(`argument ${label} ${OFFSET_REQUIRED}.`);
    }
    throw new UsageError(`argument ${label} is invalid for ${path}. See ${path} --help.`);
  }
}

export function wantsJson(argv: readonly string[]): boolean {
  const delimiter = argv.indexOf('--');
  return (delimiter < 0 ? argv : argv.slice(0, delimiter)).includes('--json');
}

export function parseArguments(input: readonly string[]): Parsed {
  const argv = [...input];
  const commandIndex = argv.findIndex(arg => arg !== '--json');
  if (argv[commandIndex] === 'query') {
    let queryIndex = commandIndex + 1;
    while (argv[queryIndex] === '--json') queryIndex++;
    const delimiter = argv.indexOf('--');
    const beforeDelimiter = argv.slice(queryIndex, delimiter < 0 ? undefined : delimiter);
    if (!Object.hasOwn(grammar.children!.query!.children!, argv[queryIndex] ?? '')
      && !beforeDelimiter.some(arg => arg === '-h' || arg === '--help')) {
      argv.splice(queryIndex, 0, 'text');
    }
  }

  let parser = grammar;
  const command: string[] = [];
  let values: Record<string, JsonValue> = Object.create(null);
  const supplied = new Set<string>();
  let positionalIndex = 0;
  let literal = false;
  const path = () => ['remember', ...command].join(' ');
  const reset = () => {
    values = Object.create(null);
    for (const action of parser.actions) {
      if (action.default !== undefined) values[action.name] = action.default;
    }
    supplied.clear();
  };
  const invalid = () => new UsageError(`Invalid arguments for ${path()}. See ${path()} --help.`);
  const missing = (labels: string[]) => new UsageError(
    `the following arguments are required: ${labels.join(', ')}. See ${path()} --help.`,
  );
  reset();
  for (let index = 0; index < argv.length; index++) {
    const token = argv[index]!;
    if (!literal && token === '--') {
      literal = true;
      continue;
    }
    const optionLike = (value: string) => value.startsWith('-') && value !== '-' && !/^-\d*(?:\.\d+|\d)$/.test(value);
    if (!literal && optionLike(token)) {
      const equals = token.indexOf('=');
      const flag = equals < 0 ? token : token.slice(0, equals);
      const actions = parser.actions.filter(action => action.flags.includes(flag));
      const matches = actions.length || !flag.startsWith('--') ? actions
        : parser.actions.filter(action => action.flags.some(candidate => candidate.startsWith(flag)));
      if (matches.length !== 1) throw invalid();
      const action = matches[0]!;
      const canonicalFlag = action.flags.at(-1)!;
      const noValue = !['value', 'append'].includes(action.mode);
      if (noValue && equals >= 0) {
        throw new UsageError(`argument ${argumentLabel(action)} is invalid for ${path()}. See ${path()} --help.`);
      }
      if (action.mode === 'help') return { kind: 'help', text: formatHelp(parser, path()) };
      if (action.mode === 'version') return { kind: 'version' };
      supplied.add(canonicalFlag);
      if (action.mode === 'constant') {
        values[action.name] = action.constant ?? null;
        continue;
      }
      const raw = equals < 0 ? argv[++index] : token.slice(equals + 1);
      if (raw === undefined || (equals < 0 && optionLike(raw))) {
        throw new UsageError(`argument ${argumentLabel(action)} is invalid for ${path()}. See ${path()} --help.`);
      }
      const value = convert(action, raw, path());
      const previous = values[action.name];
      values[action.name] = action.mode === 'append' ? [...(Array.isArray(previous) ? previous : []), value] : value;
      continue;
    }
    if (parser.children) {
      const child = Object.hasOwn(parser.children, token) ? parser.children[token] : undefined;
      if (literal) throw invalid();
      if (!child) {
        throw new UsageError(`argument ${parser.subcommandDestination} is invalid for ${path()}. See ${path()} --help.`);
      }
      command.push(token);
      parser = child;
      reset();
      continue;
    }
    const action = parser.actions.filter(action => !action.flags.length)[positionalIndex];
    if (!action) throw invalid();
    const value = convert(action, token, path());
    const previous = values[action.name];
    if (action.nargs === '+') {
      values[action.name] = [...(Array.isArray(previous) ? previous : []), value];
    } else {
      values[action.name] = value;
      positionalIndex++;
    }
  }
  if (parser.children) {
    if (!command.length) throw new UsageError('A command is required.');
    // argparse reports the destination of the required subparser.
    throw missing([parser.subcommandDestination!]);
  }
  const required = parser.actions.filter(action => action.required &&
    (action.flags.length ? !supplied.has(action.flags.at(-1)!) : !Object.hasOwn(values, action.name)));
  if (required.length) throw missing(required.map(argumentLabel));
  for (const group of parser.groups ?? []) {
    const given = [...supplied].filter(flag => group.flags.includes(flag));
    if (group.required && !given.length) {
      throw invalid();
    }
    if (given.length > 1) {
      throw new UsageError(`argument ${given[1]} is invalid for ${path()}. See ${path()} --help.`);
    }
  }
  return { kind: 'command', args: new Arguments(command.join(' '), values) };
}

export function rootHelp(): string {
  return formatHelp(grammar, 'remember');
}

export function commandPaths(parser = grammar, prefix = ''): string[] {
  return parser.children ? Object.entries(parser.children).flatMap(([name, child]) =>
    commandPaths(child, prefix ? `${prefix} ${name}` : name)) : [prefix];
}
