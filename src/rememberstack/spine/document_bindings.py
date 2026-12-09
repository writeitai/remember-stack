"""D102/D167 document-local exact-name binding projection and its rebuilds.

One derivation, three writers (identity design §3.1.2): the
``maintain_document_entity_binding()`` trigger after each decision insert, the
live-lineage rebuild (:func:`rebuild_document_bindings_on`, run by version
removal, the reconcile worker, unarchive and the full repair) and the setup
passes of :class:`DocumentBindingRebuilder`. Each row records the contract
that last wrote it; the contract only rises ``document-t0-v1 <
document-t0-v2 < explicit`` through one SQL upsert all three share.
"""

from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import bindparam
from sqlalchemy import DateTime
from sqlalchemy import RowMapping
from sqlalchemy import text
from sqlalchemy import Uuid
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.spine.live_carriage import LIVE_CARRIAGE_SQL

DOCUMENT_BINDING_GENERATION: Final = "document-t0-v2"
"""The feature/projection contract the resolver stamps and replays (D167)."""

DOCUMENT_BINDING_V1: Final = "document-t0-v1"
"""D102's match-biased contract: membership history that never authorizes replay."""

EXPLICIT_CONTRACT: Final = "explicit"
"""Rows derived from explicit decisions (stored ``decided_by = 'human'``)."""

COUNTED_CONTRACTS: Final = (DOCUMENT_BINDING_GENERATION, EXPLICIT_CONTRACT)
"""Contracts whose rows authorize replay or count as a conflict."""

_CONTRACT_RANK: Final = {
    DOCUMENT_BINDING_V1: 1,
    DOCUMENT_BINDING_GENERATION: 2,
    EXPLICIT_CONTRACT: 3,
}
"""The order ``upsert_document_entity_binding()`` raises a row's contract in."""

ANCHOR_BASES: Final = frozenset(
    {
        "t3_match",  # Historical pre-D176 anchor basis.
        "t4_match",
        "mint_no_candidates",
        "mint_names_only",
        "t4_new",
        "t4_unsure",
    }
)
"""``recognition_basis`` values of a v2 decision that anchors its row."""

DOCUMENT_BINDING_REBUILD_PAGE_SIZE: Final = 1_000
"""Maximum decisions or documents read in one setup page."""


class DocumentBindingRebuildError(RuntimeError):
    """Historical binding state cannot be verified, so replay stays disabled."""


@dataclass(frozen=True)
class BindingDecision:
    """One resolution decision and the document it was made in."""

    decision_id: UUID
    decided_at: datetime
    doc_id: UUID
    entity_id: UUID
    method: str
    is_new_entity: bool
    decided_by: str
    features: dict[str, object] | None

    @classmethod
    def from_row(cls, row: RowMapping) -> "BindingDecision":
        """Read the columns every binding query selects."""
        return cls(
            decision_id=row["decision_id"],
            decided_at=row["decided_at"],
            doc_id=row["doc_id"],
            entity_id=row["entity_id"],
            method=str(row["method"]),
            is_new_entity=bool(row["is_new_entity"]),
            decided_by=str(row["decided_by"]),
            features=row["features"],
        )


def binding_rows(
    *,
    deployment_id: UUID,
    decisions: Iterable[BindingDecision],
    aliases: Mapping[UUID, tuple[str, ...]],
) -> list[dict[str, object]]:
    """Derive each decision's rows (oldest first) by the §3.1.2 derivation table.

    A decision with a ``document_t0`` coordinate yields its row; a
    coordinate-less (pre-D102) one is expanded conservatively over its
    entity's canonical alias lemmas in ``aliases``. Rows with the same key are
    merged in this order by ``upsert_document_entity_binding()``, the one
    upsert the trigger also uses.
    """
    rows: list[dict[str, object]] = []
    for decision in decisions:
        contract, lemmas, anchored = _derive(decision=decision, aliases=aliases)
        rows.extend(
            {
                "deployment_id": deployment_id,
                "doc_id": decision.doc_id,
                "canonical_lemma": lemma,
                "entity_id": decision.entity_id,
                "recorded_contract": contract,
                "anchor_decision_id": decision.decision_id if anchored else None,
                "anchor_decided_at": decision.decided_at if anchored else None,
            }
            for lemma in lemmas
        )
    return rows


def _derive(
    *, decision: BindingDecision, aliases: Mapping[UUID, tuple[str, ...]]
) -> tuple[str, tuple[str, ...], bool]:
    """(contract, lemmas, anchors?) of one decision, per the derivation table."""
    coordinate = _document_coordinate(features=decision.features)
    if coordinate is not None:
        coordinate_contract, doc_id, lemma = coordinate
        if doc_id != decision.doc_id:
            raise DocumentBindingRebuildError(
                "document_t0 decision doc_id disagrees with its mention"
            )
        lemmas: tuple[str, ...] = (lemma,)
    else:
        coordinate_contract = None
        lemmas = aliases.get(decision.entity_id, ())
    if decision.decided_by == "human":
        return EXPLICIT_CONTRACT, lemmas, False
    if coordinate_contract == DOCUMENT_BINDING_GENERATION:
        basis = (decision.features or {}).get("recognition_basis")
        return DOCUMENT_BINDING_GENERATION, lemmas, basis in ANCHOR_BASES
    if coordinate_contract == DOCUMENT_BINDING_V1:
        anchored = decision.method == "T4_small" and not decision.is_new_entity
        return DOCUMENT_BINDING_V1, lemmas, anchored
    return DOCUMENT_BINDING_V1, lemmas, False


def _document_coordinate(
    *, features: dict[str, object] | None
) -> tuple[str, UUID, str] | None:
    """Return a validated (contract, doc_id, lemma) or None for a pre-D102 decision."""
    if not isinstance(features, dict):
        return None
    raw = features.get("document_t0")
    if not isinstance(raw, dict):
        return None
    contract = raw.get("contract")
    if contract not in (DOCUMENT_BINDING_V1, DOCUMENT_BINDING_GENERATION):
        return None
    raw_doc_id = raw.get("doc_id")
    lemma = raw.get("canonical_lemma")
    if not isinstance(raw_doc_id, str) or not isinstance(lemma, str) or not lemma:
        raise DocumentBindingRebuildError(
            f"malformed {contract} resolution decision feature"
        )
    try:
        doc_id = UUID(raw_doc_id)
    except ValueError as error:
        raise DocumentBindingRebuildError(
            f"{contract} resolution decision has an invalid doc_id"
        ) from error
    return str(contract), doc_id, lemma


def canonical_alias_lemmas(
    *, connection: Connection, deployment_id: UUID, decisions: Iterable[BindingDecision]
) -> dict[UUID, tuple[str, ...]]:
    """Canonical alias lemmas of the entities of coordinate-less decisions."""
    entity_ids = tuple(
        dict.fromkeys(
            decision.entity_id
            for decision in decisions
            if _document_coordinate(features=decision.features) is None
        )
    )
    if not entity_ids:
        return {}
    lemmas: dict[UUID, list[str]] = {entity_id: [] for entity_id in entity_ids}
    for row in connection.execute(
        _CANONICAL_ALIASES,
        {"deployment_id": deployment_id, "entity_ids": list(entity_ids)},
    ).mappings():
        lemmas[row["entity_id"]].append(str(row["normalized_lemma"]))
    return {entity_id: tuple(values) for entity_id, values in lemmas.items()}


def rebuild_document_bindings_on(
    *, connection: Connection, deployment_id: UUID, doc_id: UUID
) -> None:
    """Replace one document's rows from its live-carried decisions (§3.1.2).

    Takes the lineage lock (the ``documents`` row ``FOR UPDATE``; a caller
    that already holds it, such as version removal, simply keeps it), deletes
    the document's whole binding prefix and reinserts it from every decision
    whose claim a live version still carries, whatever its contract, with the
    conservative alias expansion of coordinate-less decisions. An archived or
    deleted lineage, or one whose testimony is all withdrawn, ends with none.
    """
    connection.execute(_LOCK_LINEAGE, {"doc_id": doc_id})
    connection.execute(
        _CLEAR_DOCUMENT_BINDINGS, {"deployment_id": deployment_id, "doc_id": doc_id}
    )
    decisions = tuple(
        BindingDecision.from_row(row)
        for row in connection.execute(
            _SELECT_LIVE_DOCUMENT_DECISIONS,
            {"deployment_id": deployment_id, "doc_id": doc_id},
        ).mappings()
    )
    rows = binding_rows(
        deployment_id=deployment_id,
        decisions=decisions,
        aliases=canonical_alias_lemmas(
            connection=connection, deployment_id=deployment_id, decisions=decisions
        ),
    )
    if rows:
        connection.execute(_UPSERT_BINDING, rows)


class DocumentBindingRebuilder:
    """Bring a deployment's projection to ``document-t0-v2`` before replay is used."""

    def __init__(self, *, engine: Engine) -> None:
        """Bind the idempotent setup repair to one deployment database."""
        self._engine = engine

    def rebuild_if_needed(self, *, deployment_id: UUID) -> bool:
        """Run the explicit pass (v1) or the full repair (NULL), then enable v2.

        Returns true only when work was necessary. New deployments already
        carry the current generation. A v1 deployment keeps v1, which disables
        replay, until the explicit pass and its verifier finish; any other
        value is cleared and fully repaired. Both are idempotent: after a
        crash the next setup simply runs them again.
        """
        with self._engine.begin() as connection:
            generation = connection.execute(
                _LOCK_GENERATION, {"deployment_id": deployment_id}
            ).scalar_one()
            if generation == DOCUMENT_BINDING_GENERATION:
                return False
            if generation != DOCUMENT_BINDING_V1:
                connection.execute(
                    _DISABLE_GENERATION, {"deployment_id": deployment_id}
                )
        if generation == DOCUMENT_BINDING_V1:
            self._explicit_pass(deployment_id=deployment_id)
            verified = self._verify_explicit(deployment_id=deployment_id)
        else:
            self._full_repair(deployment_id=deployment_id)
            verified = self._verify_complete(deployment_id=deployment_id)
        if not verified:
            raise DocumentBindingRebuildError(
                "document binding rebuild could not represent every live document "
                "resolution decision"
            )
        with self._engine.begin() as connection:
            connection.execute(
                _ENABLE_GENERATION,
                {
                    "deployment_id": deployment_id,
                    "generation": DOCUMENT_BINDING_GENERATION,
                },
            )
        return True

    def _explicit_pass(self, *, deployment_id: UUID) -> None:
        """Raise every live explicit decision's rows to ``explicit`` (§3.1.2 step 2).

        Pages explicit decisions through ``ix_resdec_explicit``. Each
        document's rows are written under its lineage lock after re-checking
        live carriage, by the shared upsert, never a bare update.
        """
        for page in self._explicit_pages(deployment_id=deployment_id):
            by_doc: dict[UUID, list[BindingDecision]] = {}
            for decision in page:
                by_doc.setdefault(decision.doc_id, []).append(decision)
            for doc_id, decisions in by_doc.items():
                with self._engine.begin() as connection:
                    connection.execute(_LOCK_LINEAGE, {"doc_id": doc_id})
                    live = tuple(
                        BindingDecision.from_row(row)
                        for row in connection.execute(
                            _RECHECK_EXPLICIT,
                            {
                                "deployment_id": deployment_id,
                                "doc_id": doc_id,
                                "decision_ids": [d.decision_id for d in decisions],
                                "decided_ats": [d.decided_at for d in decisions],
                            },
                        ).mappings()
                    )
                    rows = binding_rows(
                        deployment_id=deployment_id,
                        decisions=live,
                        aliases=canonical_alias_lemmas(
                            connection=connection,
                            deployment_id=deployment_id,
                            decisions=live,
                        ),
                    )
                    if rows:
                        connection.execute(_UPSERT_BINDING, rows)

    def _verify_explicit(self, *, deployment_id: UUID) -> bool:
        """Every live explicit decision has ``explicit`` rows with no v1 anchor."""
        return all(
            self._rows_cover(deployment_id=deployment_id, decisions=page)
            for page in self._explicit_pages(deployment_id=deployment_id)
        )

    def _rows_cover(
        self, *, deployment_id: UUID, decisions: Sequence[BindingDecision]
    ) -> bool:
        """Each row the decisions derive exists at its contract or above.

        Keys are the derived ones, alias-expanded for coordinate-less
        decisions, so a row under another lemma never stands in for a missing
        one; a row above ``document-t0-v1`` must hold no v1 anchor. Anchors are
        not compared with a recomputed winner: the resolver validates an
        anchor before use (§3.1.2), and an invalid one only loses its
        citation and its place in the default order.
        """
        with self._engine.connect() as connection:
            expected = binding_rows(
                deployment_id=deployment_id,
                decisions=decisions,
                aliases=canonical_alias_lemmas(
                    connection=connection,
                    deployment_id=deployment_id,
                    decisions=decisions,
                ),
            )
            if not expected:
                return True
            stored = connection.execute(
                _EXPECTED_ROWS,
                {
                    "deployment_id": deployment_id,
                    "doc_ids": [row["doc_id"] for row in expected],
                    "lemmas": [row["canonical_lemma"] for row in expected],
                    "entity_ids": [row["entity_id"] for row in expected],
                    "contract": DOCUMENT_BINDING_GENERATION,
                },
            ).mappings()
            return all(
                found["recorded_contract"] is not None
                and _CONTRACT_RANK[str(found["recorded_contract"])]
                >= _CONTRACT_RANK[str(row["recorded_contract"])]
                and found["anchor_ok"]
                for row, found in zip(expected, stored, strict=True)
            )

    def _explicit_pages(
        self, *, deployment_id: UUID
    ) -> Iterable[list[BindingDecision]]:
        """Keyset pages of live-carried explicit decisions, oldest first."""
        cursor_decided_at: datetime | None = None
        cursor_decision_id: UUID | None = None
        while True:
            with self._engine.connect() as connection:
                page = [
                    BindingDecision.from_row(row)
                    for row in connection.execute(
                        _EXPLICIT_PAGE,
                        {
                            "deployment_id": deployment_id,
                            "cursor_decided_at": cursor_decided_at,
                            "cursor_decision_id": cursor_decision_id,
                            "limit": DOCUMENT_BINDING_REBUILD_PAGE_SIZE,
                        },
                    ).mappings()
                ]
            if not page:
                return
            yield page
            cursor_decided_at = page[-1].decided_at
            cursor_decision_id = page[-1].decision_id

    def _full_repair(self, *, deployment_id: UUID) -> None:
        """Replace every document's rows with the live-lineage rebuild (§3.1.2 step 3).

        Every document is visited, archived and deleted ones included, so a
        stale anchor or a row of removed testimony is removed even where no
        live decision remains.
        """
        cursor: UUID | None = None
        while True:
            with self._engine.connect() as connection:
                doc_ids = tuple(
                    connection.execute(
                        _DOCUMENT_PAGE,
                        {
                            "deployment_id": deployment_id,
                            "after": cursor,
                            "limit": DOCUMENT_BINDING_REBUILD_PAGE_SIZE,
                        },
                    ).scalars()
                )
            if not doc_ids:
                return
            for doc_id in doc_ids:
                with self._engine.begin() as connection:
                    rebuild_document_bindings_on(
                        connection=connection,
                        deployment_id=deployment_id,
                        doc_id=doc_id,
                    )
            cursor = doc_ids[-1]

    def _verify_complete(self, *, deployment_id: UUID) -> bool:
        """Every live-carried decision's derived rows exist (``_rows_cover``)."""
        cursor_decided_at: datetime | None = None
        cursor_decision_id: UUID | None = None
        while True:
            with self._engine.connect() as connection:
                rows = tuple(
                    connection.execute(
                        _VERIFICATION_PAGE,
                        {
                            "deployment_id": deployment_id,
                            "cursor_decided_at": cursor_decided_at,
                            "cursor_decision_id": cursor_decision_id,
                            "limit": DOCUMENT_BINDING_REBUILD_PAGE_SIZE,
                        },
                    ).mappings()
                )
            if not rows:
                return True
            page = [BindingDecision.from_row(row) for row in rows]
            if not self._rows_cover(deployment_id=deployment_id, decisions=page):
                return False
            cursor_decided_at = page[-1].decided_at
            cursor_decision_id = page[-1].decision_id


_DECISION_COLUMNS = """
    decision.decision_id, decision.decided_at, mention.doc_id,
    decision.entity_id, decision.method::text AS method,
    decision.is_new_entity, decision.decided_by::text AS decided_by,
    decision.features
"""

_LIVE_DECISION_JOINS = """
    JOIN mentions mention
      ON mention.deployment_id = decision.deployment_id
     AND mention.mention_id = decision.mention_id
    JOIN claims cl
      ON cl.deployment_id = mention.deployment_id
     AND cl.claim_id = mention.claim_id
"""

_LOCK_GENERATION = text(
    """
    SELECT document_binding_generation
    FROM deployments
    WHERE deployment_id = :deployment_id
    FOR UPDATE
    """
)

_DISABLE_GENERATION = text(
    """
    UPDATE deployments SET document_binding_generation = NULL
    WHERE deployment_id = :deployment_id
    """
)

_ENABLE_GENERATION = text(
    """
    UPDATE deployments
    SET document_binding_generation = :generation
    WHERE deployment_id = :deployment_id
    """
)

_LOCK_LINEAGE = text("SELECT doc_id FROM documents WHERE doc_id = :doc_id FOR UPDATE")
"""The D135 lineage lock; conflicts with the resolver's ``FOR SHARE`` source check."""

_CLEAR_DOCUMENT_BINDINGS = text(
    """
    DELETE FROM document_entity_bindings
    WHERE deployment_id = :deployment_id AND doc_id = :doc_id
    """
)

_SELECT_LIVE_DOCUMENT_DECISIONS = text(
    f"""
    SELECT {_DECISION_COLUMNS}
    FROM resolution_decisions decision
    {_LIVE_DECISION_JOINS}
    WHERE decision.deployment_id = :deployment_id
      AND mention.doc_id = :doc_id
      AND {LIVE_CARRIAGE_SQL}
    ORDER BY decision.decided_at, decision.decision_id
    """
)

_CANONICAL_ALIASES = text(
    """
    SELECT entity_id, normalized_lemma
    FROM aliases
    WHERE deployment_id = :deployment_id
      AND entity_id IN :entity_ids
      AND provenance = 'llm_canonical'
    ORDER BY entity_id, normalized_lemma
    """
).bindparams(bindparam("entity_ids", expanding=True))

_UPSERT_BINDING = text(
    """
    SELECT upsert_document_entity_binding(
        :deployment_id, :doc_id, :canonical_lemma, :entity_id, :recorded_contract,
        :anchor_decision_id, :anchor_decided_at
    )
    """
).bindparams(
    bindparam("anchor_decision_id", type_=Uuid()),
    bindparam("anchor_decided_at", type_=DateTime(timezone=True)),
)
"""The shared derivation upsert (migration p9_74_0095), also used by the trigger."""

_EXPLICIT_PAGE = text(
    f"""
    SELECT {_DECISION_COLUMNS}
    FROM resolution_decisions decision
    {_LIVE_DECISION_JOINS}
    WHERE decision.deployment_id = :deployment_id
      AND decision.decided_by = 'human'
      AND (
        CAST(:cursor_decided_at AS timestamptz) IS NULL
        OR (decision.decided_at, decision.decision_id)
           > (:cursor_decided_at, :cursor_decision_id)
      )
      AND {LIVE_CARRIAGE_SQL}
    ORDER BY decision.decided_at, decision.decision_id
    LIMIT :limit
    """
)
"""One keyset page of live-carried explicit decisions (``ix_resdec_explicit``)."""

_RECHECK_EXPLICIT = text(
    f"""
    SELECT {_DECISION_COLUMNS}
    FROM unnest(CAST(:decision_ids AS uuid[]), CAST(:decided_ats AS timestamptz[]))
         AS page(decision_id, decided_at)
    JOIN resolution_decisions decision
      ON decision.deployment_id = :deployment_id
     AND decision.decision_id = page.decision_id
     AND decision.decided_at = page.decided_at
    {_LIVE_DECISION_JOINS}
    WHERE mention.doc_id = :doc_id
      AND decision.decided_by = 'human'
      AND {LIVE_CARRIAGE_SQL}
    ORDER BY decision.decided_at, decision.decision_id
    """
)
"""A document's explicit decisions of one page that live testimony still carries,
re-read under the lineage lock."""

_EXPECTED_ROWS = text(
    """
    SELECT binding.recorded_contract,
           binding.recorded_contract IS NULL
           OR binding.recorded_contract = 'document-t0-v1'
           OR binding.anchor_decision_id IS NULL
           OR anchor.features -> 'document_t0' ->> 'contract' = :contract AS anchor_ok
    FROM unnest(
      CAST(:doc_ids AS uuid[]), CAST(:lemmas AS text[]), CAST(:entity_ids AS uuid[])
    ) WITH ORDINALITY AS expected(doc_id, canonical_lemma, entity_id, position)
    LEFT JOIN document_entity_bindings binding
      ON binding.deployment_id = :deployment_id
     AND binding.doc_id = expected.doc_id
     AND binding.canonical_lemma = expected.canonical_lemma
     AND binding.entity_id = expected.entity_id
    LEFT JOIN resolution_decisions anchor
      ON anchor.deployment_id = binding.deployment_id
     AND anchor.decision_id = binding.anchor_decision_id
     AND anchor.decided_at = binding.anchor_decided_at
    ORDER BY expected.position
    """
)
"""Each expected row in order: its stored contract (NULL when missing) and
whether a row above v1 is free of a v1 anchor."""

_DOCUMENT_PAGE = text(
    """
    SELECT doc_id
    FROM documents
    WHERE deployment_id = :deployment_id
      AND (CAST(:after AS uuid) IS NULL OR doc_id > CAST(:after AS uuid))
    ORDER BY doc_id
    LIMIT :limit
    """
)

_VERIFICATION_PAGE = text(
    f"""
    SELECT {_DECISION_COLUMNS}
    FROM resolution_decisions decision
    {_LIVE_DECISION_JOINS}
    WHERE decision.deployment_id = :deployment_id
      AND (
        CAST(:cursor_decided_at AS timestamptz) IS NULL
        OR (decision.decided_at, decision.decision_id)
           > (:cursor_decided_at, :cursor_decision_id)
      )
      AND {LIVE_CARRIAGE_SQL}
    ORDER BY decision.decided_at, decision.decision_id
    LIMIT :limit
    """
)
