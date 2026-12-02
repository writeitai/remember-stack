"""Export the Python CLI's public grammar for the Node entry point.

Run with Python 3.13 to update the checked-in grammar. New argparse action
types fail generation until the Node parser supports them.
"""

from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path
import sys

from remember import __version__
from remember.cli import _build_parser

OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "packages/typescript-client/src/cli/grammar.generated.json"
)
ACTION_MODES = {
    argparse._StoreAction: "value",
    argparse._AppendAction: "append",
    argparse._StoreTrueAction: "constant",
    argparse._StoreConstAction: "constant",
    argparse._HelpAction: "help",
    argparse._VersionAction: "version",
}
VALUE_TYPES = {
    None: None,
    "str": None,
    "Path": None,
    "int": "integer",
    "float": "number",
    "UUID": "uuid",
    "_layer_list": "layers",
    "_timestamp_argument": "timestamp",
    "parse_argument": "json",
}


def grammar(parser: argparse.ArgumentParser) -> dict[str, object]:
    """Describe one parser level without depending on terminal help wrapping."""
    actions = []
    children = {}
    groups = []
    destination = None
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            destination = action.dest
            summaries = {item.dest: item.help for item in action._choices_actions}
            for name, child in action.choices.items():
                children[name] = {"summary": summaries.get(name), **grammar(child)}
            continue

        mode = ACTION_MODES[type(action)]
        action_type = VALUE_TYPES[getattr(action.type, "__name__", None)]
        if action.nargs not in (None, 0, "?", "+"):
            raise ValueError(f"Unsupported nargs for {action.dest}")
        row = {
            "name": action.dest,
            "flags": action.option_strings,
            "mode": mode,
            "type": action_type,
            "nargs": action.nargs or None,
            "required": action.required or None,
            "default": action.default
            if mode not in ("help", "version") and action.default != argparse.SUPPRESS
            else None,
            "constant": getattr(action, "const", None) if mode == "constant" else None,
            "choices": list(action.choices) if action.choices is not None else None,
            "metavar": action.metavar,
            "help": action.help,
        }
        actions.append({key: value for key, value in row.items() if value is not None})
    for group in parser._mutually_exclusive_groups:
        groups.append(
            {
                "required": group.required,
                "flags": [action.option_strings[-1] for action in group._group_actions],
            }
        )
    return {
        "actions": actions,
        **({"description": parser.description} if parser.description else {}),
        **({"epilog": parser.epilog} if parser.epilog else {}),
        **({"children": children} if children else {}),
        **({"subcommandDestination": destination} if destination else {}),
        **({"groups": groups} if groups else {}),
    }


def render(value: dict[str, object], indent: str = "") -> str:
    """Keep option entries on one line so grammar changes are easy to review."""
    lines = []
    for key, item in value.items():
        if key == "children":
            assert isinstance(item, dict)
            entries = (
                f"{indent}    {json.dumps(name)}: {render(child, indent + '    ')}"
                for name, child in item.items()
            )
            formatted = "{\n" + ",\n".join(entries) + f"\n{indent}  }}"
        elif key in ("actions", "groups"):
            assert isinstance(item, list)
            entries = (f"{indent}    {json.dumps(row)}" for row in item)
            formatted = "[\n" + ",\n".join(entries) + f"\n{indent}  ]"
        else:
            formatted = json.dumps(item)
        lines.append(f'{indent}  "{key}": {formatted}')
    return "{\n" + ",\n".join(lines) + f"\n{indent}}}"


def main() -> int:
    text = render({"pythonVersion": __version__, **grammar(_build_parser())}) + "\n"
    if sys.argv[1:] == ["--check"]:
        previous = OUTPUT.read_text() if OUTPUT.exists() else ""
        if previous != text:
            sys.stderr.writelines(
                difflib.unified_diff(
                    previous.splitlines(keepends=True),
                    text.splitlines(keepends=True),
                    fromfile=str(OUTPUT),
                    tofile="Python CLI grammar",
                )
            )
            return 1
        return 0
    OUTPUT.write_text(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
