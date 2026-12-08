"""D118 durable normalization and ordered fact-application preparation.

Entity units remain membership/barrier work. Only their canonical subject's
least admitted application may be prepared while inference runs without locks.
"""

from collections.abc import Iterator
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from hashlib import sha256
import json
from typing import Any
from uuid import UUID
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.core.concise_adjudication import PROMPT_RENDERER_VERSION
from rememberstack.model.fact_application import AssertionKind
from rememberstack.model.fact_application import FactApplicationDecision
from rememberstack.model.provider_cost import has_provider_dispatch_scope
from rememberstack.model.relations import NormalizationResponse
from rememberstack.spine.provider_cost import lock_managed_application_stream_on

_LIVE_MANAGED_APPLICATION_MEMBERSHIP = """
    (measurement.delivery_state = 'accepted'
     AND version.status NOT IN ('failed', 'deleted')
     AND version.deleted_at IS NULL AND lineage.deleted_at IS NULL
     AND (measurement.provider_cost_tariffs IS NULL OR (
         measurement.provider_cost_closed_at IS NULL
         AND outcome.measurement_id IS NULL
         AND measurement.processing_profile_id NOT LIKE ALL(ARRAY['%-claims-v1','%-sources-v1'])
         AND COALESCE(CAST(measurement.v4_dispatch_authorization->>'dispatch_expires_at'
                          AS timestamptz), '-infinity') > clock_timestamp()
     )))
"""
_MANAGED_APPLICATION_ELIGIBLE = f"""
    (EXISTS (
      SELECT 1 FROM normalize_observation_staging staged
      WHERE staged.deployment_id=a.deployment_id AND staged.application_id=a.application_id
    ) AND NOT EXISTS (
      SELECT 1
      FROM normalize_observation_staging staged
      LEFT JOIN managed_ingest_measurements measurement
        ON measurement.deployment_id=staged.deployment_id
       AND measurement.version_id=staged.version_id
      LEFT JOIN managed_ingest_outcomes outcome USING (measurement_id)
      LEFT JOIN document_versions version
        ON version.deployment_id=staged.deployment_id AND version.version_id=staged.version_id
      LEFT JOIN documents lineage
        ON lineage.deployment_id=version.deployment_id AND lineage.doc_id=version.doc_id
      WHERE staged.deployment_id=a.deployment_id AND staged.application_id=a.application_id
        AND {_LIVE_MANAGED_APPLICATION_MEMBERSHIP} IS NOT TRUE
    ))
"""


_UNSCOPED_APPLICATION_ELIGIBLE = """
    NOT EXISTS (
      SELECT 1
      FROM normalize_observation_staging staged
      JOIN managed_ingest_measurements measurement USING (deployment_id, version_id)
      WHERE staged.deployment_id=a.deployment_id AND staged.application_id=a.application_id
        AND measurement.provider_cost_tariffs IS NOT NULL
    )
"""
_STREAM_APPLICATION_ELIGIBLE = f"""
    ({_UNSCOPED_APPLICATION_ELIGIBLE} OR EXISTS (
      SELECT 1
      FROM normalize_observation_staging staged
      JOIN managed_ingest_measurements measurement USING (deployment_id, version_id)
      LEFT JOIN managed_ingest_outcomes outcome USING (measurement_id)
      JOIN document_versions version USING (deployment_id, version_id)
      JOIN documents lineage ON lineage.deployment_id=version.deployment_id AND lineage.doc_id=version.doc_id
      WHERE staged.deployment_id=a.deployment_id AND staged.application_id=a.application_id
        AND {_LIVE_MANAGED_APPLICATION_MEMBERSHIP}
    ))
"""
_RETIRED_MANAGED_MEMBERSHIP = """
    SELECT staged.application_id, staged.version_id
    FROM normalize_observation_staging staged
    JOIN fact_applications a USING (deployment_id, application_id)
    JOIN managed_ingest_measurements measurement USING (deployment_id, version_id)
    JOIN document_versions version USING (deployment_id, version_id)
    JOIN documents lineage ON lineage.deployment_id=version.deployment_id AND lineage.doc_id=version.doc_id
    LEFT JOIN managed_ingest_outcomes outcome USING (measurement_id)
    WHERE a.deployment_id=:deployment_id AND a.subject_entity_id=ANY(:members)
      AND a.applied_at IS NULL
      AND (
        version.status IN ('failed', 'deleted') OR version.deleted_at IS NOT NULL OR lineage.deleted_at IS NOT NULL
        OR (measurement.provider_cost_tariffs IS NOT NULL AND (
            measurement.provider_cost_closed_at IS NOT NULL OR outcome.measurement_id IS NOT NULL
            OR measurement.processing_profile_id LIKE ANY(ARRAY['%-claims-v1','%-sources-v1'])
            OR CAST(measurement.v4_dispatch_authorization->>'dispatch_expires_at'
                    AS timestamptz) <= clock_timestamp()
        ))
      )
"""


class ApplicationInputChanged(RuntimeError):
    """Retry preparation after an input participant changed while acquiring locks."""


class FactApplicationStreamBlocked(Exception):
    """The canonical stream needs another delivery before it can advance."""


@dataclass(frozen=True)
class PreparedApplication:
    """One durable attempt; the provider must echo its identity on publication."""

    application_id: UUID
    attempt_id: UUID
    input_hash: str
    inputs: dict[str, Any]
    decision: FactApplicationDecision | None


def canonical_json(value: object) -> str:
    """Encode store values deterministically for fingerprints and JSONB payloads."""

    def encode(item: object) -> str:
        """Normalize only database UUIDs and aware instants, rejecting unknown types."""
        if isinstance(item, UUID):
            return str(item)
        if isinstance(item, datetime) and item.tzinfo is not None:
            return item.astimezone(timezone.utc).isoformat()
        raise TypeError(
            f"unsupported application snapshot value: {type(item).__name__}"
        )

    return json.dumps(
        value, default=encode, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def canonical_entity(
    *, connection: Connection, deployment_id: UUID, entity_id: UUID
) -> UUID:
    """Follow redirects under the identity lock and reject a broken/cyclic chain."""
    row = connection.execute(
        text("""
        WITH RECURSIVE chain AS (
          SELECT entity_id, merged_into, ARRAY[entity_id] AS path FROM entities
          WHERE deployment_id=:deployment_id AND entity_id=:entity_id
          UNION ALL
          SELECT e.entity_id,e.merged_into,c.path || e.entity_id
          FROM entities e JOIN chain c ON e.entity_id=c.merged_into
          WHERE e.deployment_id=:deployment_id AND NOT e.entity_id=ANY(c.path)
        ) SELECT entity_id FROM chain WHERE merged_into IS NULL
        """),
        {"deployment_id": deployment_id, "entity_id": entity_id},
    ).scalar_one_or_none()
    if row is None:
        raise ApplicationInputChanged("entity redirect has no surviving canonical root")
    return UUID(str(row))


def entity_members(
    *, connection: Connection, deployment_id: UUID, root: UUID
) -> list[UUID]:
    """Return the reverse redirect closure, without changing stored assertion IDs."""
    return list(
        connection.execute(
            text("""
        WITH RECURSIVE members AS (
          SELECT entity_id FROM entities WHERE deployment_id=:deployment_id AND entity_id=:root
          UNION
          SELECT e.entity_id FROM entities e JOIN members m ON e.merged_into=m.entity_id
          WHERE e.deployment_id=:deployment_id
        ) SELECT entity_id FROM members ORDER BY entity_id
        """),
            {"deployment_id": deployment_id, "root": root},
        ).scalars()
    )


@contextmanager
def application_block(
    *, connection: Connection, deployment_id: UUID, subject_entity_id: UUID
) -> Iterator[tuple[UUID, list[UUID]]]:
    """Acquire the identity, then the canonical entity lock in their global order."""
    connection.execute(
        text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:key,0))"),
        {"key": f"{deployment_id}:identity-epoch"},
    )
    root = canonical_entity(
        connection=connection, deployment_id=deployment_id, entity_id=subject_entity_id
    )
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"{deployment_id}:obs:{root}"},
    )
    yield (
        root,
        entity_members(connection=connection, deployment_id=deployment_id, root=root),
    )


@dataclass(frozen=True)
class PublishedNormalization:
    """One claim's frozen normalization output and when it was published.

    ``normalized_at`` (the row's ``created_at``) bounds recognition's
    committed-decision lookup to the partitions decided since (D167 §3.3.4).
    """

    response: NormalizationResponse
    accepted: tuple[tuple[AssertionKind, int], ...]
    normalized_at: datetime


class FactApplicationCatalog:
    """The two internal stores, with no fact identity guesses during normalization."""

    def __init__(self, *, engine: Engine) -> None:
        """Bind to the ordinary application role's database engine."""
        self._engine = engine

    def normalization(
        self, *, deployment_id: UUID, claim_id: UUID, normalizer_version: str
    ) -> PublishedNormalization | None:
        """Read the first complete response and its frozen original-array ordinals."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text("""
              SELECT output,accepted_outputs,created_at FROM normalization_outputs
              WHERE deployment_id=:deployment_id AND claim_id=:claim_id
                AND normalizer_version=:normalizer_version
            """),
                    {
                        "deployment_id": deployment_id,
                        "claim_id": claim_id,
                        "normalizer_version": normalizer_version,
                    },
                )
                .mappings()
                .one_or_none()
            )
        return self._normalization_value(row=dict(row)) if row is not None else None

    @staticmethod
    def _normalization_value(*, row: Mapping[str, Any]) -> "PublishedNormalization":
        """Decode one immutable response; original ordinals remain unchanged."""
        return PublishedNormalization(
            response=NormalizationResponse.model_validate(row["output"]),
            accepted=tuple(
                (entry["kind"], entry["ordinal"]) for entry in row["accepted_outputs"]
            ),
            normalized_at=row["created_at"],
        )

    def publish_normalization(
        self,
        *,
        deployment_id: UUID,
        claim_id: UUID,
        normalizer_version: str,
        output: NormalizationResponse,
        accepted: tuple[tuple[AssertionKind, int], ...],
    ) -> "PublishedNormalization":
        """Publish response plus dispositions once; a racing loser reads the winner."""
        if len(set(accepted)) != len(accepted):
            raise ValueError("accepted output coordinates cannot repeat")
        for kind, ordinal in accepted:
            values = output.relations if kind == "relation" else output.observations
            if (
                kind not in ("relation", "observation")
                or ordinal < 0
                or ordinal >= len(values)
            ):
                raise ValueError("accepted ordinal must address the original response")
        params = {
            "deployment_id": deployment_id,
            "claim_id": claim_id,
            "normalizer_version": normalizer_version,
            "output": output.model_dump_json(),
            "accepted": canonical_json(
                [
                    {"kind": kind, "ordinal": ordinal}
                    for kind, ordinal in sorted(accepted)
                ]
            ),
        }
        with self._engine.begin() as connection:
            connection.execute(
                text("""
              INSERT INTO normalization_outputs(deployment_id,claim_id,normalizer_version,output,accepted_outputs)
              VALUES (:deployment_id,:claim_id,:normalizer_version,CAST(:output AS jsonb),CAST(:accepted AS jsonb))
              ON CONFLICT DO NOTHING
            """),
                params,
            )
            row = (
                connection.execute(
                    text("""
              SELECT output,accepted_outputs,created_at FROM normalization_outputs
              WHERE deployment_id=:deployment_id AND claim_id=:claim_id AND normalizer_version=:normalizer_version
            """),
                    params,
                )
                .mappings()
                .one()
            )
            return self._normalization_value(row=dict(row))

    def stage(
        self,
        *,
        deployment_id: UUID,
        claim_id: UUID,
        normalizer_version: str,
        kind: AssertionKind,
        ordinal: int,
        adjudicator_version: str,
        subject_entity_id: UUID,
        object_entity_id: UUID | None,
        version_ids: tuple[UUID, ...],
        context_bindings: tuple[tuple[int, UUID, UUID], ...] = (),
    ) -> UUID:
        """Register one accepted assertion, complete context, and version memberships.

        ``context_bindings`` is the complete ordinal/entity/decision set. Empty
        is valid. The application is not visible without that complete set.
        """
        ordinals = [item[0] for item in context_bindings]
        if len(set(ordinals)) != len(ordinals):
            raise ValueError("context binding ordinals cannot repeat")
        params = {
            "deployment_id": deployment_id,
            "claim_id": claim_id,
            "normalizer_version": normalizer_version,
            "kind": kind,
            "ordinal": ordinal,
            "adjudicator_version": adjudicator_version,
            "subject": subject_entity_id,
            "object": object_entity_id,
            "application_id": uuid4(),
        }
        with self._engine.begin() as connection:
            inserted = connection.execute(
                text("""
              INSERT INTO fact_applications(application_id,deployment_id,claim_id,normalizer_version,
                output_kind,output_ordinal,adjudicator_version,subject_entity_id,object_entity_id)
              SELECT :application_id,:deployment_id,:claim_id,:normalizer_version,:kind,:ordinal,
                     :adjudicator_version,:subject,:object
              FROM normalization_outputs n WHERE n.deployment_id=:deployment_id
                AND n.claim_id=:claim_id AND n.normalizer_version=:normalizer_version
                AND EXISTS (SELECT 1 FROM jsonb_array_elements(n.accepted_outputs) x
                            WHERE x->>'kind'=:kind AND (x->>'ordinal')::int=:ordinal)
              ON CONFLICT DO NOTHING
              RETURNING application_id
            """),
                params,
            ).scalar_one_or_none()
            app = (
                connection.execute(
                    text("""
              SELECT * FROM fact_applications WHERE deployment_id=:deployment_id AND claim_id=:claim_id
                AND normalizer_version=:normalizer_version AND output_kind=:kind
                AND output_ordinal=:ordinal AND adjudicator_version=:adjudicator_version
            """),
                    params,
                )
                .mappings()
                .one()
            )
            params["application_id"] = app["application_id"]
            if inserted is not None:
                seen_entities: set[UUID] = set()
                for bind_ordinal, entity_id, decision_id in context_bindings:
                    if entity_id in seen_entities:
                        continue
                    seen_entities.add(entity_id)
                    bind_params = {
                        **params,
                        "ordinal": bind_ordinal,
                        "entity_id": entity_id,
                        "decision_id": decision_id,
                    }
                    valid = connection.execute(
                        text("""
                      SELECT 1 FROM resolution_decisions d
                      WHERE d.deployment_id=:deployment_id
                        AND d.decision_id=:decision_id
                        AND d.entity_id=:entity_id
                        AND d.superseded_by IS NULL
                        AND EXISTS (
                          SELECT 1 FROM mentions m
                          WHERE m.mention_id=d.mention_id
                            AND m.deployment_id=:deployment_id
                            AND m.claim_id=:claim_id
                        )
                    """),
                        bind_params,
                    ).scalar_one_or_none()
                    if valid is None:
                        raise ValueError(
                            "context binding must cite a live resolver decision "
                            "for this claim and entity"
                        )
                    connection.execute(
                        text("""
                      INSERT INTO application_context_bindings(
                        deployment_id, application_id, ordinal, entity_id,
                        resolver_decision_id)
                      VALUES (:deployment_id, :application_id, :ordinal, :entity_id,
                              :decision_id)
                      ON CONFLICT DO NOTHING
                    """),
                        bind_params,
                    )
            # Already applied applications still get memberships. The barrier must see
            # their entity unit before receipt-based retirement; no support is relinked.
            for version_id in sorted(set(version_ids)):
                connection.execute(
                    text("""
                  INSERT INTO normalize_observation_staging(deployment_id,version_id,claim_id,
                    subject_entity_id,statement,doc_id,normalizer_version,application_id)
                  SELECT a.deployment_id,:version_id,a.claim_id,a.subject_entity_id,
                         CASE WHEN a.output_kind='observation' THEN
                           n.output->'observations'->a.output_ordinal->>'statement' END,
                         c.doc_id,a.normalizer_version,a.application_id
                  FROM fact_applications a JOIN claims c USING(deployment_id,claim_id)
                  JOIN normalization_outputs n USING(deployment_id,claim_id,normalizer_version)
                  WHERE a.application_id=:application_id AND a.deployment_id=:deployment_id
                  ON CONFLICT DO NOTHING
                """),
                    {**params, "version_id": version_id},
                )
            return UUID(str(app["application_id"]))

    @staticmethod
    def admit_head(
        *,
        connection: Connection,
        deployment_id: UUID,
        members: list[UUID],
        normalizer_version: str,
        adjudicator_versions: tuple[str, str],
        defer_blocked: bool = False,
    ) -> Mapping[str, Any] | None:
        """Admit a finite eligible set, then return only the canonical stream's head."""
        params = {
            "deployment_id": deployment_id,
            "members": members,
            "normalizer_version": normalizer_version,
            "adjudicator_versions": list(adjudicator_versions),
        }
        scoped = has_provider_dispatch_scope()
        worker_eligibility = (
            _MANAGED_APPLICATION_ELIGIBLE if scoped else _UNSCOPED_APPLICATION_ELIGIBLE
        )
        if (
            scoped
            or connection.execute(
                text(f"SELECT EXISTS ({_RETIRED_MANAGED_MEMBERSHIP})"), params
            ).scalar_one()
        ):
            # A historical worker can be the only runnable worker on this
            # stream when a sibling quote never admitted the facts layer.
            lock_managed_application_stream_on(
                connection=connection, deployment_id=deployment_id
            )
            # The application FK serializes new membership against removal of
            # an expired source. Keep its immutable claim and application.
            retired_apps = (
                connection.execute(
                    text(f"""
                  SELECT a.application_id FROM fact_applications a
                  WHERE a.deployment_id=:deployment_id AND a.application_id IN (
                    SELECT application_id FROM ({_RETIRED_MANAGED_MEMBERSHIP}) retired
                  )
                  ORDER BY a.application_id FOR UPDATE
                """),
                    params,
                )
                .scalars()
                .all()
            )
            if retired_apps:
                from rememberstack.spine.fact_adjudication import active_flush_version
                from rememberstack.spine.work_ledger import (
                    retire_managed_application_memberships_on,
                )

                retired_sources = connection.execute(
                    text(f"""
                      SELECT version_id, array_agg(application_id ORDER BY application_id) AS application_ids
                      FROM ({_RETIRED_MANAGED_MEMBERSHIP}) retired
                      WHERE application_id=ANY(:retired_apps)
                      GROUP BY version_id ORDER BY version_id
                    """),
                    {**params, "retired_apps": list(retired_apps)},
                ).mappings()
                component_version = active_flush_version()
                for retired in retired_sources:
                    retire_managed_application_memberships_on(
                        connection=connection,
                        deployment_id=deployment_id,
                        version_id=retired["version_id"],
                        application_ids=retired["application_ids"],
                        component_version=component_version,
                    )
        rows = (
            connection.execute(
                text(f"""
          SELECT a.application_id FROM fact_applications a JOIN claims c USING(deployment_id,claim_id)
          WHERE a.deployment_id=:deployment_id AND a.subject_entity_id=ANY(:members)
            AND a.normalizer_version=:normalizer_version AND a.adjudicator_version=ANY(:adjudicator_versions)
            AND a.applied_at IS NULL AND a.admission_sequence IS NULL
            AND {_STREAM_APPLICATION_ELIGIBLE}
            AND EXISTS (
              SELECT 1 FROM normalize_observation_staging s JOIN obs_flush_entity_units u
                ON u.deployment_id=s.deployment_id AND u.version_id=s.version_id
               AND u.normalizer_version=s.normalizer_version AND u.subject_entity_id=s.subject_entity_id
              WHERE s.deployment_id=a.deployment_id AND s.application_id=a.application_id
                AND NOT EXISTS (SELECT 1 FROM processing_state p WHERE p.deployment_id=u.deployment_id
                  AND p.target_kind='entity' AND p.target_id=u.unit_id AND p.stage='adjudicate_observations'
                  AND p.status='dead_letter'))
          ORDER BY c.asserted_at NULLS LAST,c.claim_id,a.output_kind,a.output_ordinal,a.application_id LIMIT 128
        """),
                params,
            )
            .scalars()
            .all()
        )
        for application_id in rows:
            connection.execute(
                text("""UPDATE fact_applications
              SET admission_sequence=nextval('fact_application_admission_sequence')
              WHERE application_id=:application_id AND admission_sequence IS NULL
            """),
                {"application_id": application_id},
            )
        # Retire receipt-backed new memberships only after their entity units exist.
        connection.execute(
            text("""
          DELETE FROM normalize_observation_staging s USING fact_applications a
          WHERE s.deployment_id=:deployment_id AND s.application_id=a.application_id
            AND a.subject_entity_id=ANY(:members) AND a.applied_at IS NOT NULL
            AND EXISTS (SELECT 1 FROM obs_flush_entity_units u WHERE u.deployment_id=s.deployment_id
              AND u.version_id=s.version_id AND u.normalizer_version=s.normalizer_version
              AND u.subject_entity_id=s.subject_entity_id)
        """),
            params,
        )
        row = (
            connection.execute(
                text(f"""
          SELECT a.*, ({worker_eligibility}) AS worker_eligible
          FROM fact_applications a WHERE a.deployment_id=:deployment_id
            AND a.subject_entity_id=ANY(:members) AND a.applied_at IS NULL
            AND a.admission_sequence IS NOT NULL
            AND {_STREAM_APPLICATION_ELIGIBLE}
            AND EXISTS (
              SELECT 1 FROM normalize_observation_staging staged
              WHERE staged.deployment_id=a.deployment_id AND staged.application_id=a.application_id
            )
          ORDER BY a.admission_sequence LIMIT 1
        """),
                params,
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        if row["worker_eligible"]:
            return dict(row)
        if defer_blocked:
            raise FactApplicationStreamBlocked()
        return None

    def publish_decision(
        self,
        *,
        deployment_id: UUID,
        prepared: PreparedApplication,
        decision: FactApplicationDecision,
    ) -> bool:
        """CAS the first complete answer; late replies cannot replace another attempt."""
        with self._engine.begin() as connection:
            result = connection.execute(
                text("""
              UPDATE fact_applications a SET decision=CAST(:decision AS jsonb)
              WHERE deployment_id=:deployment_id AND application_id=:application_id
                AND attempt_id=:attempt_id AND input_hash=:input_hash
                AND decision IS NULL AND applied_at IS NULL
                AND NOT EXISTS (SELECT 1 FROM unnest(a.input_claim_ids) id
                  WHERE NOT EXISTS (SELECT 1 FROM claims c WHERE c.deployment_id=a.deployment_id AND c.claim_id=id))
              RETURNING application_id
            """),
                {
                    "deployment_id": deployment_id,
                    "application_id": prepared.application_id,
                    "attempt_id": prepared.attempt_id,
                    "input_hash": prepared.input_hash,
                    "decision": decision.model_dump_json(),
                },
            )
            return result.scalar_one_or_none() is not None

    def attempt_replaced(
        self, *, deployment_id: UUID, prepared: PreparedApplication
    ) -> bool:
        """Check a lost publish CAS for changed inputs on the still-pending head."""
        with self._engine.connect() as connection:
            return bool(
                connection.execute(
                    text("""
                    SELECT EXISTS (
                      SELECT 1 FROM fact_applications
                      WHERE deployment_id=:deployment_id AND application_id=:application_id
                        AND applied_at IS NULL
                        AND (attempt_id IS DISTINCT FROM :attempt_id
                             OR input_hash IS DISTINCT FROM :input_hash)
                    )
                    """),
                    {
                        "deployment_id": deployment_id,
                        "application_id": prepared.application_id,
                        "attempt_id": prepared.attempt_id,
                        "input_hash": prepared.input_hash,
                    },
                ).scalar_one()
            )


def snapshot_hash(*, snapshot: Mapping[str, Any], question_identity: str) -> str:
    """Fingerprint complete domain inputs plus the projector that will render them.

    The snapshot contains only the budgeted provenance. The renderer version
    is part of this attempt's identity: a new projector
    cannot reuse a frozen answer, and a retry of the same attempt rebuilds the
    same names from the same frozen rows.
    """
    renderer_version = f"{PROMPT_RENDERER_VERSION}:jev:{question_identity}"
    return sha256(
        canonical_json(
            {"renderer_version": renderer_version, "snapshot": dict(snapshot)}
        ).encode()
    ).hexdigest()


_VERSION_APPLICATIONS = """
WITH version_claims AS (
 SELECT DISTINCT cl.claim_id,cl.doc_id FROM claims cl JOIN chunk_claims cc ON cc.claim_id=cl.claim_id
 JOIN chunks ch ON ch.chunk_id=cc.chunk_id
 WHERE cl.deployment_id=:deployment_id AND ch.deployment_id=:deployment_id
   AND ch.version_id=:version_id
   AND ch.representation_id=:representation_id
   AND ch.chunker_version=:chunker_version AND cl.extractor_version=:extractor_version
), expected AS (
 SELECT cl.*,n.normalizer_version AS receipt,x->>'kind' AS kind,(x->>'ordinal')::int AS ordinal
 FROM version_claims cl LEFT JOIN normalization_outputs n ON n.deployment_id=:deployment_id
   AND n.claim_id=cl.claim_id AND n.normalizer_version=:normalizer_version
 LEFT JOIN LATERAL jsonb_array_elements(n.accepted_outputs) x ON true
), applications AS (
 SELECT e.*,a.application_id,a.applied_at,a.subject_entity_id FROM expected e
 LEFT JOIN fact_applications a ON a.deployment_id=:deployment_id AND a.claim_id=e.claim_id
   AND a.normalizer_version=:normalizer_version AND a.output_kind=e.kind AND a.output_ordinal=e.ordinal
   AND a.adjudicator_version=CASE WHEN e.kind='relation' THEN :relation_version ELSE :observation_version END
)
"""


def register_version_applications_on(
    *, connection: Connection, parameters: dict[str, Any]
) -> None:
    """Attach later D56 version memberships from retained receipts before fan-out."""
    missing = connection.execute(
        text(
            _VERSION_APPLICATIONS
            + """
      SELECT EXISTS(SELECT 1 FROM applications WHERE receipt IS NULL OR (kind IS NOT NULL AND application_id IS NULL))
    """
        ),
        parameters,
    ).scalar_one()
    if missing:
        raise ApplicationInputChanged(
            "normalization barrier lacks a frozen response or accepted application"
        )
    connection.execute(
        text(
            _VERSION_APPLICATIONS
            + """
      INSERT INTO normalize_observation_staging(deployment_id,version_id,application_id,claim_id,
        subject_entity_id,statement,doc_id,normalizer_version)
      SELECT :deployment_id,:version_id,a.application_id,a.claim_id,a.subject_entity_id,
             CASE WHEN a.kind='observation' THEN n.output->'observations'->a.ordinal->>'statement' END,
             a.doc_id,:normalizer_version FROM applications a
      JOIN normalization_outputs n ON n.deployment_id=:deployment_id AND n.claim_id=a.claim_id
        AND n.normalizer_version=:normalizer_version
      WHERE a.application_id IS NOT NULL ON CONFLICT DO NOTHING
    """
        ),
        parameters,
    )


def version_applications_ready_on(
    *, connection: Connection, parameters: dict[str, Any]
) -> bool:
    """Prove exact frozen output membership applied, including zero-output receipts."""
    return not connection.execute(
        text(
            _VERSION_APPLICATIONS
            + """
      SELECT EXISTS(SELECT 1 FROM applications WHERE receipt IS NULL
        OR (kind IS NOT NULL AND (application_id IS NULL OR applied_at IS NULL)))
    """
        ),
        parameters,
    ).scalar_one()
