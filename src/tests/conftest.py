"""Test-suite-wide isolation from the developer's local `.env`.

Importing `markitdown` pulls in `magika`, whose `__init__` calls
`dotenv.load_dotenv(dotenv.find_dotenv())` at import time. That walks up from the
working directory and loads this repository's `.env` into the process
environment for the whole pytest run — before any test executes, because
collection imports every test module.

Any `BaseSettings` constructed afterwards therefore inherits the developer's
local bindings. That made the suite pass in CI (no `.env` present) while failing
locally, which is the worst failure mode available: green where nobody is
looking and red where the work happens.

The optional pins below are the ones that change provider request payloads
rather than merely supplying a credential, so a leaked value silently alters what
a test asserts. Tests needing them set them explicitly with
`monkeypatch.setenv`, which runs after this fixture and therefore still wins.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
from typing import Any

import pytest

#: Optional pins that alter provider request payloads when present.
_LEAKY_OPTIONAL_PINS = (
    "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER",
    "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER",
    "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY",
    "REMEMBERSTACK_OPENROUTER_ZDR",
    "REMEMBERSTACK_OPENROUTER_MAX_COMPLETION_TOKENS",
    "REMEMBERSTACK_OPENROUTER_REASONING_EFFORT",
    "REMEMBERSTACK_OPENROUTER_REASONING_EFFORT_MAP",
    "REMEMBERSTACK_OPENROUTER_INVALID_COMPLETION_CAPTURE_DIR",
    "REMEMBERSTACK_IMAGE_DESCRIPTION_ZDR",
    "REMEMBERSTACK_TYPESAFE_ROUTE",
)


@pytest.fixture(autouse=True)
def isolate_optional_provider_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove ambient optional provider pins for the duration of each test.

    Credentials and connection settings are deliberately left alone: the
    Postgres-gated tests rely on them being present.
    """
    for name in _LEAKY_OPTIONAL_PINS:
        monkeypatch.delenv(name, raising=False)


#: The engine's default fact adjudicator is Jev, a System One provider the
#: suite's fake chat providers cannot serve. Tests run the ``prompt`` engine
#: unless they select Jev or read the real default after deleting this pin.
FACT_ENGINE_TEST_PIN = ("REMEMBERSTACK_FACT_ADJUDICATION_ENGINE", "prompt")


@pytest.fixture(autouse=True)
def pin_prompt_fact_engine() -> Iterator[None]:
    """Run the fake-provider suite on the ``prompt`` fact engine.

    Its own patch context, so a test's ``monkeypatch.undo()`` keeps the pin;
    a test's ``monkeypatch.delenv`` still reads the real default.
    """
    with pytest.MonkeyPatch.context() as pin:
        pin.delenv("REMEMBERSTACK_FACT_ENGINE", raising=False)
        pin.setenv(*FACT_ENGINE_TEST_PIN)
        yield


#: The client connection variables (D136 §8.2). A developer's own key, engine
#: URL or project must never leak into a test, and no test may read or write the
#: developer's real credential file.
_CLIENT_CONNECTION_VARIABLES = (
    "REMEMBER_API_KEY",
    "REMEMBER_API_URL",
    "REMEMBER_PROJECT",
    "REMEMBER_ISSUER",
    "REMEMBER_MCP_URL",
    "XDG_CONFIG_HOME",
)


@pytest.fixture(autouse=True)
def isolate_client_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Give every test an empty client environment and its own config directory."""
    from remember.connection import clear_host_cache
    from remember.issuer import clear_metadata_cache

    for name in _CLIENT_CONNECTION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "REMEMBER_CONFIG_DIR", str(tmp_path_factory.mktemp("remember-config"))
    )
    clear_host_cache()
    clear_metadata_cache()


@pytest.fixture(scope="session")
def object_store_outage_canary() -> dict[str, Any]:
    """The reserved outage envelope used by both SDKs' credential canary tests."""
    root = Path(__file__).resolve().parents[2]
    fixture = (
        root / "packages/typescript-client/tests/fixtures/object-store-outage.json"
    )
    return json.loads(fixture.read_text(encoding="utf-8"))
