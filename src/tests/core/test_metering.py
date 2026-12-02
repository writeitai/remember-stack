"""Route cost classes and the doc-text character count."""

from __future__ import annotations

import pytest

from rememberstack.core.conversion import STOCK_CONVERSION_ROUTE_NAMES
from rememberstack.core.managed_tokens import normalize_token_input
from rememberstack.core.managed_tokens import processed_input_tokens
from rememberstack.core.metering import cost_class_for_route
from rememberstack.core.metering import FREE_ROUTES
from rememberstack.core.metering import normalized_character_count
from rememberstack.core.metering import UnmeteredRouteError


def test_every_stock_route_is_billed_or_free() -> None:
    """A metered deployment can run every route the engine ships by default."""
    for route in set(STOCK_CONVERSION_ROUTE_NAMES.values()) - FREE_ROUTES:
        cost_class_for_route(route=route)


def test_pdf_is_scan_images_are_image_and_local_readers_are_text() -> None:
    """Every PDF bills pages, every OCR+description image one image; readers characters."""
    assert cost_class_for_route(route="pdf") == "doc-scan"
    assert cost_class_for_route(route="image_ocr_description") == "image"
    for route in ("text", "markitdown", "office", "spreadsheet", "email"):
        assert cost_class_for_route(route=route) == "doc-text"


@pytest.mark.parametrize("route", ["mistral_ocr", "x"])
def test_provider_routes_without_a_class_are_refused(route: str) -> None:
    """A route that would call a provider unbilled never runs under metering."""
    with pytest.raises(UnmeteredRouteError, match="rate_class_unavailable"):
        cost_class_for_route(route=route)


def test_whitespace_runs_count_once() -> None:
    """Each maximal whitespace run is one character; every other scalar is one."""
    assert normalized_character_count(text="a  b\n\n\tc") == 5
    assert normalized_character_count(text="  é") == 2
    assert normalized_character_count(text="") == 0


@pytest.mark.parametrize(
    ("sections", "quantity"),
    [
        pytest.param(
            ("before <|endoftext|>", "<|endofprompt|> after"), 16, id="markers"
        ),
        pytest.param(("中文測試", "日本語のメモ。", "한국어 메모"), 13, id="CJK"),
        pytest.param(
            ("\u3000hi\t\nthere\u00a0", "\u0085\u1680\u202f世界\u2029\u200a"),
            3,
            id="whitespace",
        ),
        pytest.param(('def f(x):\n\treturn {"count": x + 1}',), 13, id="code"),
        pytest.param((" \t", "\u2009"), 0, id="empty"),
        pytest.param(("line 42 中文 foo()\n" * 8192,), 49152, id="long"),
    ],
)
def test_d123_offline_token_vectors(sections: tuple[str, ...], quantity: int) -> None:
    assert processed_input_tokens(sections=sections) == quantity


def test_d123_normalization_uses_only_the_pinned_unicode_property() -> None:
    assert normalize_token_input(sections=(" \u001cA\u200bB\u001f", "\u00a0")) == (
        "\u001cA\u200bB\u001f"
    )
    with pytest.raises(UnicodeEncodeError):
        processed_input_tokens(sections=("\ud800",))
