"""Replay qualification on a private clone of one retained store (design §15).

The engine's own job runs, with auto-merge on and the shipped thresholds:
setup seeds the convergence generation (``prepare_identity_convergence``),
then ``converge_identities --until-settled`` nominates, asks Jev, merges,
records cannot-links and refreshes merged survivors' profiles, exactly as
the operations command does. Only the Jev client is wrapped, so the replay
stops for good at a hard call limit.

The report covers one store: roots before and after, merges, cannot-links,
outcomes by kind, current guard refusals by guard, duplicate current facts
per survivor before and after its merges, Jev calls and spend. It also
applies the two gates against the fixture's labels for this store's real
pairs (plan slice 6): no labelled ``different`` pair ends in one closure,
and no labelled ``same`` pair is left as a current ``guard_refused`` pair.

The engine must be a private restored copy, migrated to head: the replay
writes merges, verdicts and requests to it.
"""

from collections import Counter
from collections.abc import Iterable
from collections.abc import Mapping
from decimal import Decimal
import re
import threading
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.model import ProviderCallUsage
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine.identity_convergence import converge_identities
from rememberstack.spine.identity_convergence import CURRENT_GUARD_REFUSALS
from rememberstack.spine.identity_convergence import identity_convergence_held
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import prepare_identity_convergence


class CallLimitReachedError(RuntimeError):
    """The replay's hard Jev call limit was reached; the replay stops."""


class CappedSystemOne:
    """A System One client that refuses every call past ``max_calls``.

    The refusal is not a provider error, so the job raises it once the calls
    in flight are collected and the replay ends there (design §4.2).
    """

    def __init__(self, *, client: SystemOnePort, max_calls: int) -> None:
        """Wrap ``client``; ``max_calls`` must be positive."""
        if max_calls <= 0:
            raise ValueError("the replay needs a positive call limit")
        self._client = client
        self._max_calls = max_calls
        self._lock = threading.Lock()
        self.calls = 0

    def evaluate(self, **kwargs: Any) -> Any:
        """Count the call, then ask; refuse once the limit is reached."""
        with self._lock:
            if self.calls >= self._max_calls:
                raise CallLimitReachedError(
                    f"the replay reached its limit of {self._max_calls} Jev calls"
                )
            self.calls += 1
        return self._client.evaluate(**kwargs)


class SpendMeter:
    """Sums every metered provider call by tier (Jev and profile embeddings)."""

    def __init__(self) -> None:
        """Start empty."""
        self._lock = threading.Lock()
        self.calls: Counter[str] = Counter()
        self.cost_usd: dict[str, Decimal] = {}

    def record(
        self,
        *,
        call_key: str,
        tier: str | None,
        usage: ProviderCallUsage,
        outcome: str = "ok",
    ) -> None:
        """Add one call's receipt."""
        del call_key, outcome
        name = tier or "untiered"
        with self._lock:
            self.calls[name] += 1
            self.cost_usd[name] = self.cost_usd.get(name, Decimal(0)) + usage.cost_usd


def store_labels(
    *, fixture: Iterable[Mapping[str, Any]], store: str
) -> dict[frozenset[UUID], str]:
    """This store's real pairs and their labels, by unordered entity pair."""
    labels: dict[frozenset[UUID], str] = {}
    for record in fixture:
        source = record.get("source") or {}
        if source.get("kind") != "store" or source.get("store") != store:
            continue
        _, low, high = str(record["pair_id"]).split(":")
        labels[frozenset((UUID(low), UUID(high)))] = str(record.get("label"))
    return labels


def replay_store(
    *,
    engine: Engine,
    store: str,
    fixture: Iterable[Mapping[str, Any]],
    systemone: CappedSystemOne,
    wire_model: str,
    model_provider: ModelProviderPort,
    embedding_model: str,
    max_wait_s: float,
) -> dict[str, Any]:
    """Seed, settle with auto-merge on, and report one store (design §15)."""
    # the shipped settings, never the environment: auto-merge on, flip thresholds
    settings = IdentityConvergenceSettings.model_construct()
    if not settings.auto_merge_enabled:
        raise ValueError("the replay qualification runs with auto-merge on")
    with engine.connect() as connection:
        deployment_id = UUID(str(connection.execute(_ONE_DEPLOYMENT).scalar_one()))
    if identity_convergence_held(engine=engine, deployment_id=deployment_id):
        raise ValueError(f"{store}: the facts layer is off, so the job is held")
    before = _closures(engine=engine, deployment_id=deployment_id)
    earlier_merges = _merges(engine=engine, deployment_id=deployment_id)
    prepare_identity_convergence(
        engine=engine, deployment_id=deployment_id, settings=settings
    )
    job = IdentityConvergence(
        engine=engine,
        systemone=systemone,
        wire_model=wire_model,
        profile_refresher=EntityProfileRefresher(
            engine=engine,
            model_provider=model_provider,
            embedding_model=embedding_model,
            identity_interval_s=settings.interval_s,
        ),
        embedding_model=embedding_model,
        settings=settings,
    )
    meter = SpendMeter()
    settled = converge_identities(
        convergence=job,
        deployment_id=deployment_id,
        meter=meter,
        until_settled=True,
        retry_parked=False,
        max_wait_s=max_wait_s,
    ).as_dict()
    after = _closures(engine=engine, deployment_id=deployment_id)
    refused = _current_refusals(
        engine=engine, deployment_id=deployment_id, settings=settings
    )
    labels = store_labels(fixture=fixture, store=store)
    survivors = sorted(
        (root for root, members in after.members.items() if len(members) > 1),
        key=lambda value: value.int,
    )
    duplicates = [
        {
            "survivor": str(root),
            "members": len(after.members[root]),
            "before": sum(
                before.duplicates.get(member, 0) for member in after.members[root]
            ),
            "after": after.duplicates.get(root, 0),
        }
        for root in survivors
    ]
    wrong_merges = sorted(
        _pair_id(pair)
        for pair, label in labels.items()
        if label == "different" and _one_closure(pair=pair, root=after.root)
    )
    refused_same = sorted(
        _pair_id(pair)
        for pair, label in labels.items()
        if label == "same"
        and frozenset(after.root.get(member) for member in pair) in refused
    )
    merged_pairs = [
        pair
        for merge_id, pair in _merges(
            engine=engine, deployment_id=deployment_id
        ).items()
        if merge_id not in earlier_merges
    ]
    return {
        "store": store,
        "deployment_id": str(deployment_id),
        "settings": {
            "auto_merge_enabled": settings.auto_merge_enabled,
            "ask_both_orders": settings.ask_both_orders,
            "merge_threshold": settings.merge_threshold,
            "same_name_merge_threshold": settings.same_name_merge_threshold,
            "different_threshold": settings.different_threshold,
            "guarded_merge_accept": settings.guarded_merge_accept,
            "jev_release": settings.jev_release,
            "question_version": IDENTITY_PAIR_QUESTION_VERSION,
        },
        "roots_before": len(before.members),
        "roots_after": len(after.members),
        "settle": settled,
        "jev_calls": systemone.calls,
        "metered_calls": dict(sorted(meter.calls.items())),
        "cost_usd": {tier: str(cost) for tier, cost in sorted(meter.cost_usd.items())},
        "survivors": len(survivors),
        "duplicate_current_facts": duplicates,
        "labelled": dict(sorted(Counter(labels.values()).items())),
        "merges_by_label": dict(
            sorted(
                Counter(labels.get(pair, "unlabelled") for pair in merged_pairs).items()
            )
        ),
        "current_guard_refusals": len(refused),
        "labelled_different_merged": wrong_merges,
        "labelled_same_guard_refused": refused_same,
        "passed": settled["settled"] is True
        and settled["stopped_because"] is None
        and not wrong_merges
        and not refused_same,
    }


class _Closures:
    """Every active root's closure members and duplicate current facts."""

    def __init__(
        self,
        *,
        root: dict[UUID, UUID],
        members: dict[UUID, list[UUID]],
        duplicates: dict[UUID, int],
    ) -> None:
        self.root = root
        self.members = members
        self.duplicates = duplicates


def _closures(*, engine: Engine, deployment_id: UUID) -> _Closures:
    """Map each entity to its active root and count duplicates per root.

    A duplicate current fact is a second current observation of the closure
    with the same statement (case and spacing ignored), or a second current
    relation from the closure with the same predicate to the same object
    root. Merging two fragments that each state a fact makes one duplicate.
    """
    parameters = {"deployment_id": deployment_id}
    with engine.connect() as connection:
        root = {
            UUID(str(entity)): UUID(str(active))
            for entity, active in connection.execute(_ROOTS, parameters)
        }
        observations = connection.execute(_OBSERVATIONS, parameters).all()
        relations = connection.execute(_RELATIONS, parameters).all()
    members: dict[UUID, list[UUID]] = {}
    for entity, active in root.items():
        members.setdefault(active, []).append(entity)
    keys: dict[UUID, Counter[tuple[str, ...]]] = {}
    for subject, statement in observations:
        owner = root.get(UUID(str(subject)))
        if owner is not None:
            normalized = _SPACE.sub(" ", str(statement)).strip().casefold()
            keys.setdefault(owner, Counter())[("observation", normalized)] += 1
    for subject, predicate, target in relations:
        owner = root.get(UUID(str(subject)))
        target_root = root.get(UUID(str(target)))
        if owner is not None and target_root is not None:
            keys.setdefault(owner, Counter())[
                ("relation", str(predicate), str(target_root))
            ] += 1
    duplicates = {
        owner: sum(count - 1 for count in counts.values() if count > 1)
        for owner, counts in keys.items()
    }
    return _Closures(root=root, members=members, duplicates=duplicates)


def _one_closure(*, pair: frozenset[UUID], root: Mapping[UUID, UUID]) -> bool:
    """Both entities resolve to the same active root."""
    roots = {root.get(member) for member in pair}
    return len(roots) == 1 and None not in roots


def _pair_id(pair: frozenset[UUID]) -> str:
    low, high = sorted(pair, key=str)
    return f"{low}:{high}"


def _merges(*, engine: Engine, deployment_id: UUID) -> dict[UUID, frozenset[UUID]]:
    """Every merge event as its unordered (survivor, absorbed) pair."""
    with engine.connect() as connection:
        return {
            UUID(str(merge_id)): frozenset((UUID(str(survivor)), UUID(str(absorbed))))
            for merge_id, survivor, absorbed in connection.execute(
                _MERGE_EVENTS, {"deployment_id": deployment_id}
            )
        }


def _current_refusals(
    *, engine: Engine, deployment_id: UUID, settings: IdentityConvergenceSettings
) -> set[frozenset[UUID | None]]:
    """The §8.3 current ``guard_refused`` pairs, as unordered root pairs."""
    with engine.connect() as connection:
        rows = connection.execute(
            CURRENT_GUARD_REFUSALS,
            {
                "deployment_id": deployment_id,
                "merge_threshold": settings.merge_threshold,
                "same_name_merge_threshold": settings.same_name_merge_threshold,
                "guarded_merge_accept": settings.guarded_merge_accept,
                "model": settings.jev_release,
                "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                "state_fingerprint": settings.state_fingerprint(),
            },
        ).mappings()
        return {
            frozenset(
                (UUID(str(row["entity_id_low"])), UUID(str(row["entity_id_high"])))
            )
            for row in rows
        }


_SPACE = re.compile(r"\s+")

_MERGE_EVENTS = text(
    """
    SELECT merge_id, survivor_id, absorbed_id
    FROM merge_events
    WHERE deployment_id = :deployment_id
    """
)

_ONE_DEPLOYMENT = text("SELECT DISTINCT deployment_id FROM entities")

_ROOTS = text(
    """
    WITH RECURSIVE closure(entity_id, root_id, path) AS (
      SELECT entity_id, entity_id, ARRAY[entity_id]
      FROM entities
      WHERE deployment_id = :deployment_id AND status = 'active'
      UNION ALL
      SELECT child.entity_id, closure.root_id, closure.path || child.entity_id
      FROM closure
      JOIN entities child
        ON child.deployment_id = :deployment_id
       AND child.merged_into = closure.entity_id
       AND child.status = 'merged'
      WHERE NOT child.entity_id = ANY(closure.path)
    )
    SELECT entity_id, root_id FROM closure
    """
)
"""Every active root and every merged entity that redirects into one."""

_OBSERVATIONS = text(
    """
    SELECT subject_entity_id, statement
    FROM observations
    WHERE deployment_id = :deployment_id
      AND invalidated_at IS NULL
      AND evidence_count > 0
    """
)

_RELATIONS = text(
    """
    SELECT subject_entity_id, predicate, object_entity_id
    FROM relations
    WHERE deployment_id = :deployment_id
      AND invalidated_at IS NULL
      AND evidence_count > 0
    """
)
