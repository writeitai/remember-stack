"""The read-growth fixture's fixed plan: seed, calendar, shares, floors (D180 §8.2).

Everything here is pure: the generator's SQL takes these values as parameters,
so the same seed and size always produce the same rows.
"""

from dataclasses import dataclass
from datetime import datetime
from datetime import UTC
import hashlib
from typing import Final
from uuid import UUID

from rememberstack.core.core_manifest import CORE_MANIFEST
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS

SEED: Final = "read-growth-1"

START: Final = datetime(2026, 1, 1, tzinfo=UTC)
"""The first document arrives here: the console export's literal lower bound."""

LATE_START: Final = datetime(2026, 9, 18, tzinfo=UTC)
"""The documentation examples' "changed after" instant."""

LATE_SHARE_PERCENT: Final = 40
"""Documents arriving on or after ``LATE_START``; the rest arrive before it."""

EARLY_SPAN_SECONDS: Final = int((LATE_START - START).total_seconds())
LATE_SPAN_SECONDS: Final = 68 * 86_400
"""Late documents arrive evenly from 2026-09-18 to 2026-11-25, so the last
lineage event (an archive three days after its document) falls before
``PROJECTION_AT``."""

PROJECTION_AT: Final = datetime(2026, 11, 30, tzinfo=UTC)
"""When entity profiles are refreshed: after every other synthetic event."""

TODAY: Final = datetime(2026, 12, 1, tzinfo=UTC)
"""The ``today`` role: an instant after all synthetic data."""

MONTHS: Final = tuple(datetime(2026, month, 1, tzinfo=UTC) for month in range(1, 12))
"""The monthly partitions every size spans (January to November 2026)."""

PARTITIONED_TABLES: Final = (
    "chunks",
    "mentions",
    "resolution_decisions",
    "chunk_claims",
    "testimony_currency_events",
    "claim_extraction_decisions",
    "surface_cost_ledger",
)

PAGE_SIZE: Final = 50
FLOOR: Final = 2 * PAGE_SIZE + 1
"""Qualifying rows for every next-page value: a cursor-paged ``http`` read of
50 items needs two full pages and one more (§8.2), which also covers the
console's 60."""

SMALL_PAGE_FLOOR: Final = 60
"""Rows behind an SQL keyset next page, or an http list that pages at 20
(failed documents, identity merges): the larger of 60 and ``2 * 20 + 1``."""

ROLE_DOCUMENTS: Final = 3
"""Documents 1-3 (heaviest, typical, and the next) stay live and plain."""

HEAVIEST_CLAIMS: Final = 400
TYPICAL_CLAIMS: Final = 65
CLAIM_CYCLE: Final = (12, 20, 28, 36, 45, 55, 70, 90, 120, 174)
"""Claims per ordinary document, cycling; the mean is 65 and the maximum stays
below the heaviest document's 400."""

DEFAULT_VECTORS_PER_TARGET: Final = 10_000

ROLE_PREDICATE: Final = "works_on"
PREDICATE_COUNT: Final = 100
TAG_COUNT: Final = 60
FIRST_TAG_NAME: Final = "project:billing-migration"
"""The first role tag's name, as the documentation examples filter on it."""

COMMON_TERM: Final = "anchor"
"""A word of the synthetic vocabulary: each claim draws eight words, so the
term appears in about one claim in eight and in nearly every document."""

AUTHORS: Final = (("Alice Example", "alice@acme.com"), ("Bob Example", "bob@acme.com"))
"""Authors of document ``n`` by ``n % AUTHOR_CYCLE``; the other documents have none.
``alice@acme.com`` is the docs' author literal."""
AUTHOR_CYCLE: Final = 4
PAGE_CITATIONS: Final = 20
"""Hub documents the fixture's one compiled page cites."""

HUB_NAME: Final = "Invoice Exporter"
"""The docs' literal: their first query matches facts labelled ``invoice exporter``."""
CHAIN_NAMES: Final = (
    "Synthetic Hub Alias One",
    "Synthetic Hub Alias Two",
    "Synthetic Hub Alias Three",
)
"""The merge chain: the first is ``merged_entity``; each redirects to the next
and the last to the hub, three redirects in all."""

EXTENSIONS: Final = (
    (".pdf", "application/pdf"),
    (
        ".docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    (
        ".pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
    (".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    (".md", "text/markdown"),
    (".txt", "text/plain"),
    (".html", "text/html"),
    (".eml", "message/rfc822"),
    (".png", "image/png"),
    (".mp3", "audio/mpeg"),
    (".mp4", "video/mp4"),
    (".epub", "application/epub+zip"),
    (".ipynb", "application/x-ipynb+json"),
    (".zip", "application/zip"),
    ("", "application/octet-stream"),
)
"""One per console file type, ``other`` last (no extension)."""

WORDS: Final = (
    "anchor", "basket", "beacon", "bridge", "bucket", "candle", "canvas", "castle",
    "cobalt", "copper", "cotton", "dragon", "falcon", "forest", "garden", "ginger",
    "glider", "harbor", "hollow", "island", "jacket", "jungle", "kettle", "ladder",
    "lagoon", "magnet", "marble", "meadow", "mirror", "nickel", "orange", "oyster",
    "parcel", "pebble", "pepper", "pillow", "planet", "pocket", "puzzle", "quartz",
    "rabbit", "ribbon", "rocket", "saddle", "salmon", "silver", "spring", "statue",
    "stream", "summer", "timber", "tunnel", "turtle", "valley", "velvet", "violet",
    "walnut", "window", "winter", "wizard", "yellow", "zenith", "zipper", "python",
)  # fmt: skip
"""Sixty-four six-letter words: fixed-width text keeps every span arithmetic."""

PASSAGE_PREFIX_LENGTH: Final = 20
"""``Passage 0000001-000:`` opens every chunk."""
CLAIM_LENGTH: Final = 74
"""``Claim 0000001-000`` and eight words, with a full stop."""
SEGMENT_LENGTH: Final = 1 + CLAIM_LENGTH + 1 + 8 * 7
"""A space, the claim, a space and an eight-word filler sentence."""
CHUNK_SEPARATOR_LENGTH: Final = 2


@dataclass(frozen=True)
class PlanCounts:
    """How many documents each synthetic state or role set takes at one size."""

    size: int
    late: int
    archived: int
    forgotten: int
    superseded: int
    hub: int
    role_tags: int
    hub_evidence: int
    markdown: int
    failed: int
    converting: int

    @property
    def plain_active(self) -> int:
        """Live, unarchived documents a set can draw from (role documents excluded)."""
        return self.size - self.archived - self.forgotten - ROLE_DOCUMENTS

    def feasible(self) -> bool:
        """Whether every set fits among the documents it is drawn from.

        Late documents may all be archived or forgotten in the worst case, so
        the floor of late, live documents is checked against that bound.
        """
        return (
            self.plain_active
            >= max(
                self.hub,
                self.role_tags,
                self.superseded,
                self.hub_evidence,
                self.markdown,
                self.failed + self.converting,
            )
            and self.late - self.archived - self.forgotten >= FLOOR
        )


def plan_counts(*, size: int) -> PlanCounts:
    """Apply the §8.2 shares, raised to the floors where a share gives fewer."""
    return PlanCounts(
        size=size,
        late=_share(size=size, percent_tenths=LATE_SHARE_PERCENT * 10),
        archived=max(_share(size=size, percent_tenths=20), FLOOR),
        forgotten=_share(size=size, percent_tenths=10),
        superseded=_share(size=size, percent_tenths=25),
        hub=max(_share(size=size, percent_tenths=250), FLOOR),
        role_tags=max(_share(size=size, percent_tenths=10), FLOOR),
        hub_evidence=_share(size=size, percent_tenths=10),
        markdown=max(_share(size=size, percent_tenths=100), FLOOR),
        failed=max(_share(size=size, percent_tenths=3), SMALL_PAGE_FLOOR),
        converting=max(_share(size=size, percent_tenths=2), 1),
    )


def minimum_size() -> int:
    """The smallest document count at which every floor fits (§8.2)."""
    size = ROLE_DOCUMENTS + 1
    while not plan_counts(size=size).feasible():
        size += 1
    return size


def predicate_names() -> tuple[str, ...]:
    """The hundred predicates in draw-rank order: the role predicate first.

    The core manifest's predicates come first; the rest use the normalizer's
    ``other:`` escape form.
    """
    core = [definition.predicate for definition in CORE_MANIFEST.predicates]
    if ROLE_PREDICATE not in core:
        raise ValueError(f"role predicate {ROLE_PREDICATE!r} is not a core predicate")
    ordered = [ROLE_PREDICATE, *(name for name in core if name != ROLE_PREDICATE)]
    extra = PREDICATE_COUNT - len(ordered)
    ordered.extend(
        f"other:{WORDS[index % len(WORDS)]}_{index // len(WORDS) + 1}"
        for index in range(extra)
    )
    return tuple(ordered)


def synthetic_id(*, kind: str, key: str) -> UUID:
    """The ID the generator's SQL gives row ``key`` of ``kind``: md5(seed:kind:key)."""
    return UUID(hashlib.md5(f"{SEED}:{kind}:{key}".encode()).hexdigest())


def vector_literal(*, n: int) -> str:
    """The n-th fixture vector (n >= 1): distinct, non-zero, 1,536 dimensions.

    The D163 fixture's form, so cosine distances differ between rows; the SQL
    builds the same literal.
    """
    zeros = ",0" * (P1_VECTOR_DIMENSIONS - 2)
    return f"[{n / (n + 10000)},1{zeros}]"


def sample_size(*, requested: int, available: int) -> int:
    """Rows a target embeds: the requested count, or every row if fewer exist."""
    return min(requested, available)


def sampled_positions(*, requested: int, available: int) -> tuple[int, ...]:
    """Zero-based positions the uniform sample takes from ``available`` rows.

    The SQL keeps position r when ``r * requested % available < requested``:
    exactly ``min(requested, available)`` rows, spread evenly.
    """
    return tuple(
        position
        for position in range(available)
        if position * requested % available < requested
    )


def _share(*, size: int, percent_tenths: int) -> int:
    """Ceiling of ``size`` times a share given in tenths of a percent."""
    return -(-size * percent_tenths // 1000)
