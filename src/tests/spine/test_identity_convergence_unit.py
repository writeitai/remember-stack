"""Unit tests for D166 identity convergence's pure decision helpers (§15 unit)."""

from datetime import datetime
from datetime import timedelta
from datetime import UTC
import hashlib
import json
import math
from uuid import UUID

from pydantic import ValidationError
import pytest

from rememberstack.adapters.testing import identity_answer
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.ports.systemone import reports_unknown_model
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_convergence import alias_digest
from rememberstack.spine.identity_convergence import apply_star_rule
from rememberstack.spine.identity_convergence import backoff_exponent_cap
from rememberstack.spine.identity_convergence import backoff_slot
from rememberstack.spine.identity_convergence import canonical_pair
from rememberstack.spine.identity_convergence import closure_guard_refuses
from rememberstack.spine.identity_convergence import combine_orders
from rememberstack.spine.identity_convergence import connected_components
from rememberstack.spine.identity_convergence import decision_state_hash
from rememberstack.spine.identity_convergence import hub_guard_refuses
from rememberstack.spine.identity_convergence import identity_slot_target
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import is_same_name_pair
from rememberstack.spine.identity_convergence import merge_decision
from rememberstack.spine.identity_convergence import next_slot
from rememberstack.spine.identity_convergence import PairAnswer
from rememberstack.spine.identity_convergence import render_state
from rememberstack.spine.identity_convergence import StarStatus
from rememberstack.spine.identity_convergence import validate_answer
from rememberstack.spine.identity_convergence import verdict_key_hash
from rememberstack.spine.identity_convergence import verdict_outcome

_A = UUID("00000000-0000-0000-0000-00000000000a")
_B = UUID("00000000-0000-0000-0000-00000000000b")
_C = UUID("00000000-0000-0000-0000-00000000000c")
_D = UUID("00000000-0000-0000-0000-00000000000d")
_DEPLOYMENT = UUID("d1660000-0000-0000-0000-000000000001")
_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _age(*nodes: UUID) -> dict[UUID, tuple[datetime, int]]:
    """Ages in the given order: the first node is the oldest."""
    return {
        node: (_T0 + timedelta(seconds=index), node.int)
        for index, node in enumerate(nodes)
    }


def test_canonical_pair_orders_like_postgres_uuid() -> None:
    """(A, B) and (B, A) are one pair; byte order, not string case, decides."""
    low = UUID("0fffffff-ffff-ffff-ffff-ffffffffffff")
    high = UUID("f0000000-0000-0000-0000-000000000000")
    assert canonical_pair(high, low) == (low, high)
    assert canonical_pair(low, high) == (low, high)
    with pytest.raises(ValueError):
        canonical_pair(low, low)


def test_state_rendering_is_deterministic_and_hash_ignores_key_order() -> None:
    """A fixed state renders identically however it was assembled."""
    entity_a = {"names": ["Caroline"], "profile": "p", "facts": ["f"], "sources": []}
    entity_b = dict(reversed(list(entity_a.items())))
    first = render_state(entity_a=entity_a, entity_b=entity_a, linking=["x"])
    second = render_state(entity_a=entity_b, entity_b=entity_b, linking=["x"])
    # byte-identical as serialized, key order included (no sort_keys)
    assert json.dumps(first).encode("utf-8") == json.dumps(second).encode("utf-8")
    assert list(first) == ["entity_a", "entity_b", "facts_linking_a_and_b"]


def test_decision_state_is_exactly_the_published_tuple() -> None:
    """§6: the decision state hashes the two roots, their published profile
    hashes and alias digests, the settings fingerprint, the question version
    and the rendered linking facts, nothing else; a pair without linking
    facts hashes as it did before they were covered, and the alias digest
    ignores order and repeats."""
    low, high = canonical_pair(UUID(int=7), UUID(int=3))
    base = {
        "low": low,
        "high": high,
        "low_profile_hash": "h-low",
        "high_profile_hash": "h-high",
        "low_alias_digest": "a-low",
        "high_alias_digest": "a-high",
        "state_fingerprint": "f",
        "question_version": "q",
    }
    reference = decision_state_hash(**base)  # type: ignore[arg-type]
    assert decision_state_hash(**dict(base)) == reference  # type: ignore[arg-type]
    for field_name, other in (
        ("low", UUID(int=1)),
        ("high", UUID(int=9)),
        ("low_profile_hash", "h-low-2"),
        ("high_profile_hash", "h-high-2"),
        ("low_alias_digest", "a-low-2"),
        ("high_alias_digest", "a-high-2"),
        ("state_fingerprint", "f2"),
        ("question_version", "q2"),
        ("linking", ["Caroline works with Carolina"]),
    ):
        assert decision_state_hash(**{**base, field_name: other}) != reference  # type: ignore[arg-type]
    assert decision_state_hash(**{**base, "linking": []}) == reference  # type: ignore[arg-type]
    assert decision_state_hash(
        **{**base, "linking": ["x", "y"]}
    ) != decision_state_hash(  # type: ignore[arg-type]
        **{**base, "linking": ["y", "x"]}  # type: ignore[arg-type]
    )
    # pinned: the hash of the eight fields alone, as stored before (§6)
    assert (
        reference
        == hashlib.sha256(
            json.dumps(
                [str(low), "h-low", "a-low", str(high), "h-high", "a-high", "f", "q"],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
    )
    assert alias_digest(spellings=["Carrie", "Caroline", "Carrie"]) == alias_digest(
        spellings=["Caroline", "Carrie"]
    )
    assert alias_digest(spellings=["Caroline"]) != alias_digest(
        spellings=["Caroline", "Carrie"]
    )


def test_verdict_key_hash_changes_with_every_component() -> None:
    """Each verdict-key component re-keys the pair; equal keys hash equally."""
    base = {
        "low": _A,
        "high": _B,
        "low_profile_hash": "h1",
        "high_profile_hash": "h2",
        "model": "jev-latest",
        "question_version": "q1",
        "state_fingerprint": "s1",
    }
    reference = verdict_key_hash(**base)  # type: ignore[arg-type]
    assert verdict_key_hash(**base) == reference  # type: ignore[arg-type]
    for name, value in (
        ("low", _C),
        ("high", _D),
        ("low_profile_hash", "h9"),
        ("high_profile_hash", "h9"),
        ("model", "jev-2026"),
        ("question_version", "q2"),
        ("state_fingerprint", "s2"),
    ):
        assert verdict_key_hash(**{**base, name: value}) != reference  # type: ignore[arg-type]


def test_state_fingerprint_hashing() -> None:
    """State limits and the order rule re-key; thresholds do not."""
    settings = IdentityConvergenceSettings()
    assert settings.auto_merge_enabled is True  # the slice-6 flip
    fingerprint = settings.state_fingerprint()
    assert IdentityConvergenceSettings().state_fingerprint() == fingerprint
    for update in (
        {"ask_both_orders": False},
        {"aliases_per_entity": 3},
        {"sources_per_entity": 1},
        {"max_chars_per_text": 100},
    ):
        assert settings.model_copy(update=update).state_fingerprint() != fingerprint
    assert (
        settings.model_copy(update={"merge_threshold": 0.9}).state_fingerprint()
        == fingerprint
    )


def test_settings_read_the_identity_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every setting is configurable as REMEMBERSTACK_IDENTITY_*."""
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_AUTO_MERGE_ENABLED", "false")
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_INTERVAL_S", "30")
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_JEV_RELEASE", "jev-1.15")
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_GUARDED_MERGE_ACCEPT", "0.99")
    settings = IdentityConvergenceSettings()
    assert settings.auto_merge_enabled is False
    assert settings.interval_s == 30.0
    assert settings.jev_release == "jev-1.15"
    assert settings.guarded_merge_accept == 0.99
    bindings = settings.bindings()
    assert bindings["identity_convergence_model"] == "jev-1.15"
    assert bindings["identity_pair_question_version"] == "identity-pair-2026.12a"
    assert '"auto_merge_enabled":false' in bindings["identity_convergence_settings"]
    assert '"guarded_merge_accept":0.99' in bindings["identity_convergence_settings"]


def test_flip_settings_defaults_and_bounds() -> None:
    """The slice-6 flip (design §11 items 5 and 6): auto-merge on, both
    orders asked, ``merge_threshold`` 0.80 and ``different_threshold`` 0.90
    from the 2026-12-03 record, the pinned release jev-1.14, and the guarded
    bar unset until a passing guarded-stratum record sets it: in (0, 1] when
    set and never checked against ``merge_threshold``."""
    settings = IdentityConvergenceSettings()
    assert settings.jev_release == "jev-1.14"
    assert settings.auto_merge_enabled is True
    assert settings.ask_both_orders is True
    assert settings.merge_threshold == 0.80
    assert settings.different_threshold == 0.90
    assert settings.guarded_merge_accept is None
    assert (
        IdentityConvergenceSettings(
            merge_threshold=0.99, guarded_merge_accept=0.5
        ).guarded_merge_accept
        == 0.5
    )
    assert (
        IdentityConvergenceSettings(guarded_merge_accept=1.0).guarded_merge_accept
        == 1.0
    )
    for invalid in ({"guarded_merge_accept": 0.0}, {"guarded_merge_accept": 1.01}):
        with pytest.raises(ValidationError):
            IdentityConvergenceSettings(**invalid)  # type: ignore[arg-type]


def test_valid_answer_is_accepted() -> None:
    """A well-formed Choice answer becomes a verdict."""
    answer = validate_answer(
        answers=identity_answer(
            choice="same", p_same=0.96, p_different=0.01, p_insufficient=0.03
        )
    )
    assert answer == PairAnswer(
        choice="same",
        p_same=0.96,
        p_different=0.01,
        p_insufficient=0.03,
        confidence=0.96,
    )


@pytest.mark.parametrize(
    "mutate",
    (
        lambda a: a["identity"].update(choice="maybe"),
        lambda a: a["identity"]["probabilities"].pop("insufficient"),
        lambda a: a["identity"]["probabilities"].update(same=math.nan),
        lambda a: a["identity"]["probabilities"].update(same=math.inf),
        lambda a: a["identity"]["probabilities"].update(same=1.4, different=-0.44),
        lambda a: a["identity"]["probabilities"].update(same=0.5),
        lambda a: a["identity"].update(choice="different"),
        lambda a: a["identity"]["probabilities"].update(same="0.96"),
        lambda a: a.pop("identity"),
        lambda a: a["identity"].update(probabilities=[0.96, 0.01, 0.03]),
    ),
    ids=(
        "unknown_option",
        "missing_probability",
        "nan_probability",
        "infinite_probability",
        "out_of_range",
        "sum_not_one",
        "choice_not_argmax",
        "string_probability",
        "missing_answer",
        "probabilities_not_a_mapping",
    ),
)
def test_invalid_answers_are_failures_never_verdicts(mutate: object) -> None:
    """Every malformed answer raises ProviderInvalidResponseError (§7.2)."""
    answers = identity_answer(
        choice="same", p_same=0.96, p_different=0.01, p_insufficient=0.03
    )
    mutate(answers)  # type: ignore[operator]
    with pytest.raises(ProviderInvalidResponseError):
        validate_answer(answers=answers)


@pytest.mark.parametrize(("same_name", "bar"), [(True, 0.60), (False, 0.80)])
def test_outcome_table_at_threshold_boundaries(same_name: bool, bar: float) -> None:
    """Each kind has its own inclusive merge bar and the same cannot-link bar."""
    settings = IdentityConvergenceSettings()
    assert (
        verdict_outcome(
            choice="same",
            p_same=bar,
            p_different=0.0,
            settings=settings,
            same_name=same_name,
        )
        == "merge_worthy"
    )
    assert (
        verdict_outcome(
            choice="same",
            p_same=math.nextafter(bar, 0.0),
            p_different=0.0,
            settings=settings,
            same_name=same_name,
        )
        == "no_action"
    )
    assert verdict_outcome(
        choice="same",
        p_same=0.70,
        p_different=0.0,
        settings=settings,
        same_name=same_name,
    ) == ("merge_worthy" if same_name else "no_action")
    assert (
        verdict_outcome(
            choice="different",
            p_same=0.0,
            p_different=0.90,
            settings=settings,
            same_name=same_name,
        )
        == "different"
    )
    assert (
        verdict_outcome(
            choice="different",
            p_same=0.0,
            p_different=0.8999,
            settings=settings,
            same_name=same_name,
        )
        == "no_action"
    )
    assert (
        verdict_outcome(
            choice="insufficient",
            p_same=0.99,
            p_different=0.99,
            settings=settings,
            same_name=same_name,
        )
        == "no_action"
    )


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        ("Dana", "DANA", True),
        ("João", "Joao", True),
        ("  Dana  Lee", "Dana Lee  ", True),
        ("", "  ", False),
    ],
)
def test_same_name_pair_uses_nonempty_normalized_canonical_names(
    low: str, high: str, expected: bool
) -> None:
    assert (
        is_same_name_pair(
            low_name=normalized_lemma(surface=low),
            high_name=normalized_lemma(surface=high),
        )
        is expected
    )


@pytest.mark.parametrize("auto_merge", [True, False])
def test_merge_phase_outcome_table_at_the_guarded_bar(auto_merge: bool) -> None:
    """§8.2 rule 5, §8.3: no guard merges (``would_merge`` in a dry run); a
    guard refuses at any p_same while ``guarded_merge_accept`` is unset (bar
    NULL), refuses below a set bar with the bar recorded, and at or above it
    merges as ``guard_merged`` (a dry run's ``would_merge`` with the guard and
    bar), also when the bar is set below ``merge_threshold``."""
    merged = "merged" if auto_merge else "would_merge"
    guarded = "guard_merged" if auto_merge else "would_merge"
    assert merge_decision(
        p_same=0.70,
        guard_kind="closure",
        guarded_merge_accept=0.70,
        auto_merge=auto_merge,
    ) == (guarded, "closure", 0.70)
    assert merge_decision(
        p_same=0.95, guard_kind=None, guarded_merge_accept=None, auto_merge=auto_merge
    ) == (merged, None, None)
    assert merge_decision(
        p_same=0.95, guard_kind=None, guarded_merge_accept=0.99, auto_merge=auto_merge
    ) == (merged, None, None)
    for kind in ("hub", "closure"):
        assert merge_decision(
            p_same=1.0,
            guard_kind=kind,
            guarded_merge_accept=None,
            auto_merge=auto_merge,
        ) == ("guard_refused", kind, None)
        assert merge_decision(
            p_same=0.9899,
            guard_kind=kind,
            guarded_merge_accept=0.99,
            auto_merge=auto_merge,
        ) == ("guard_refused", kind, 0.99)
        assert merge_decision(
            p_same=0.99,
            guard_kind=kind,
            guarded_merge_accept=0.99,
            auto_merge=auto_merge,
        ) == (guarded, kind, 0.99)
        # set below merge_threshold: every merge-worthy pair clears it
        assert merge_decision(
            p_same=0.95,
            guard_kind=kind,
            guarded_merge_accept=0.5,
            auto_merge=auto_merge,
        ) == (guarded, kind, 0.5)


def test_generation_hashes_everything_that_changes_how_verdicts_apply() -> None:
    """§9: thresholds (the guarded bar included), guards, nomination limits,
    auto-merge, the release and the state configuration change the
    generation; the cadence, budgets and backoff settings do not."""
    settings = IdentityConvergenceSettings()
    reference = settings.generation()
    assert IdentityConvergenceSettings().generation() == reference
    for update in (
        {"auto_merge_enabled": False},
        {"jev_release": "jev-1.15"},
        {"merge_threshold": 0.96},
        {"same_name_merge_threshold": 0.70},
        {"different_threshold": 0.91},
        {"guarded_merge_accept": 0.99},
        {"hub_document_cap": 4},
        {"max_closure_members": 51},
        {"name_candidates": 11},
        {"vector_candidates": 6},
        {"vector_min_similarity": 0.81},
        {"ask_both_orders": False},
        {"aliases_per_entity": 3},
    ):
        assert settings.model_copy(update=update).generation() != reference, update
    for update in (
        {"interval_s": 30.0},
        {"batch_entities": 8},
        {"run_budget_s": 10.0},
        {"jev_concurrency": 1},
        {"max_attempts": 3},
        {"max_backoff_s": 60.0},
    ):
        assert settings.model_copy(update=update).generation() == reference, update


def test_same_name_bar_is_bound_without_changing_cached_decision_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variable = "REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD"
    monkeypatch.delenv(variable, raising=False)
    defaults = IdentityConvergenceSettings()
    assert defaults.same_name_merge_threshold == 0.60
    monkeypatch.setenv(variable, "1")
    configured = IdentityConvergenceSettings()
    assert (
        json.loads(configured.bindings()["identity_convergence_settings"])[
            "same_name_merge_threshold"
        ]
        == 1.0
    )
    assert configured.generation() != defaults.generation()
    assert configured.state_fingerprint() == defaults.state_fingerprint()
    for invalid in ("0", "1.01"):
        monkeypatch.setenv(variable, invalid)
        with pytest.raises(ValidationError, match="same_name_merge_threshold"):
            IdentityConvergenceSettings()


def test_backoff_exponents_clamp_at_the_first_value_reaching_the_cap() -> None:
    """§4.3: 60 s × 2^9 = 30,720 s is the first delay at or past 6 h."""
    assert backoff_exponent_cap(interval_s=60.0, max_backoff_s=21_600.0) == 9
    assert 60.0 * 2**8 < 21_600.0 <= 60.0 * 2**9
    assert backoff_exponent_cap(interval_s=3600.0, max_backoff_s=21_600.0) == 3
    assert backoff_exponent_cap(interval_s=21_600.0, max_backoff_s=21_600.0) == 0
    assert backoff_exponent_cap(interval_s=60.0, max_backoff_s=30.0) == 0


def test_one_failure_code_per_request_and_run() -> None:
    """§4.3: a counting failure takes precedence over an outage; between two
    failures of one class the first observed is kept; an outage code stops
    the run's submissions."""
    from uuid import uuid4

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityRunReport

    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    first, second, third = uuid4(), uuid4(), uuid4()
    state.fail(entity_id=first, code="identity_jev_unavailable")
    assert state.outage == "identity_jev_unavailable"
    state.fail(entity_id=first, code="identity_jev_rejected")  # counting wins
    state.fail(entity_id=first, code="identity_jev_invalid_response")  # first kept
    state.fail(entity_id=first, code="identity_heal_unavailable")
    state.fail(entity_id=second, code="identity_heal_rejected")
    state.fail(entity_id=second, code="identity_jev_model_unknown")  # outage loses
    state.fail(entity_id=third, code="identity_heal_unavailable")
    state.fail(entity_id=third, code="identity_jev_model_unknown")  # first kept
    assert state.failed == {
        first: "identity_jev_rejected",
        second: "identity_heal_rejected",
        third: "identity_heal_unavailable",
    }
    assert state.outage == "identity_jev_unavailable"  # the run's first outage


def test_both_orders_combine_conservatively() -> None:
    """Disagreeing orders yield insufficient; probabilities take the smaller value."""
    same = PairAnswer("same", 0.97, 0.01, 0.02, 0.97)
    weaker = PairAnswer("same", 0.78, 0.02, 0.20, 0.78)
    different = PairAnswer("different", 0.05, 0.92, 0.03, 0.92)
    combined = combine_orders(first=same, second=weaker)
    assert combined.choice == "same"
    assert combined.p_same == 0.78  # below the 0.80 default: no merge
    settings = IdentityConvergenceSettings()
    assert (
        verdict_outcome(
            choice=combined.choice,
            p_same=combined.p_same,
            p_different=combined.p_different,
            settings=settings,
            same_name=False,
        )
        == "no_action"
    )
    assert combine_orders(first=same, second=different).choice == "insufficient"


def test_components_are_connected_and_deterministic() -> None:
    """Edges group by connectivity regardless of input order."""
    edges = [(_C, _D), (_A, _B)]
    assert connected_components(edges=edges) == [[(_A, _B)], [(_C, _D)]]
    assert connected_components(edges=[(_B, _C), (_A, _B)]) == [[(_A, _B), (_B, _C)]]


def test_star_rule_merges_one_anchor_pair_per_component() -> None:
    """A~B, B~C qualifying with A oldest: only A merges with B; B~C waits."""
    attempts: list[tuple[UUID, UUID]] = []

    def attempt(edge: tuple[UUID, UUID]) -> StarStatus:
        attempts.append(edge)
        return "merged"

    status = apply_star_rule(
        edges={(_A, _B): 0.97, (_B, _C): 0.99}, age=_age(_A, _B, _C), attempt=attempt
    )
    assert attempts == [(_A, _B)]  # the anchor A is the oldest root
    assert status == {(_A, _B): "merged", (_B, _C): "waiting"}


def test_star_rule_tries_anchor_pairs_best_first_then_next_best() -> None:
    """A refused best pair becomes a proposal and the next-best anchor pair merges."""
    attempts: list[tuple[UUID, UUID]] = []

    def attempt(edge: tuple[UUID, UUID]) -> StarStatus:
        attempts.append(edge)
        return "refused" if edge == (_A, _C) else "merged"

    status = apply_star_rule(
        edges={(_A, _B): 0.96, (_A, _C): 0.99, (_A, _D): 0.96},
        age=_age(_A, _B, _C, _D),
        attempt=attempt,
    )
    assert attempts == [(_A, _C), (_A, _B)]  # ties by the other root's id
    assert status == {(_A, _C): "refused", (_A, _B): "merged", (_A, _D): "waiting"}


def test_star_rule_recurses_past_a_fully_refused_anchor() -> None:
    """{A, B, C}: (A, B) refused, (B, C) qualifying merges C into B in one run."""

    def attempt(edge: tuple[UUID, UUID]) -> StarStatus:
        return "refused" if _A in edge else "merged"

    status = apply_star_rule(
        edges={(_A, _B): 0.99, (_B, _C): 0.96}, age=_age(_A, _B, _C), attempt=attempt
    )
    assert status == {(_A, _B): "refused", (_B, _C): "merged"}


def test_star_rule_waits_when_an_anchor_pair_is_stale() -> None:
    """A skipped (stale) anchor pair keeps the anchor: (B, C) must not merge
    beside the star in the same run; the rest of the component waits."""
    tried: list[tuple[UUID, UUID]] = []

    def attempt(edge: tuple[UUID, UUID]) -> StarStatus:
        tried.append(edge)
        return "skipped" if _A in edge else "merged"

    status = apply_star_rule(
        edges={(_A, _B): 0.99, (_B, _C): 0.96}, age=_age(_A, _B, _C), attempt=attempt
    )
    assert tried == [(_A, _B)]
    assert status == {(_A, _B): "skipped", (_B, _C): "waiting"}


def test_star_rule_with_every_pair_refused_reaches_every_pair() -> None:
    """All refused: every pair becomes a proposal; nothing is left waiting."""
    status = apply_star_rule(
        edges={(_A, _B): 0.99, (_B, _C): 0.96, (_A, _C): 0.97},
        age=_age(_A, _B, _C),
        attempt=lambda edge: "refused",
    )
    assert set(status.values()) == {"refused"}
    assert len(status) == 3


def test_star_rule_converges_eight_fragments_in_seven_runs() -> None:
    """Eight pairwise-same fragments merge into the oldest, one per run."""
    nodes = [UUID(int=index + 1) for index in range(8)]
    age = _age(*nodes)
    roots = set(nodes)
    runs = 0
    while len(roots) > 1:
        runs += 1
        edges = {
            canonical_pair(left, right): 0.99
            for left in roots
            for right in roots
            if left.int < right.int
        }
        merged: list[tuple[UUID, UUID]] = []

        def attempt(
            edge: tuple[UUID, UUID], merged: list[tuple[UUID, UUID]] = merged
        ) -> StarStatus:
            # the older root of the pair is the anchor and survives
            anchor = min(edge, key=lambda root: age[root])
            merged.append((anchor, edge[1] if edge[0] == anchor else edge[0]))
            return "merged"

        apply_star_rule(edges=edges, age=age, attempt=attempt)
        assert len(merged) == 1
        anchor, absorbed = merged[0]
        assert anchor == nodes[0]
        roots.discard(absorbed)
    assert runs == 7
    assert roots == {nodes[0]}


def test_hub_and_closure_guards_refuse_only_when_both_sides_are_large() -> None:
    """A single-document fragment always passes the hub guard; so does a small closure."""
    assert hub_guard_refuses(survivor_documents=4, absorbed_documents=4, cap=3)
    assert not hub_guard_refuses(survivor_documents=4, absorbed_documents=3, cap=3)
    assert not hub_guard_refuses(survivor_documents=100, absorbed_documents=1, cap=3)
    assert closure_guard_refuses(survivor_members=51, absorbed_members=51, cap=50)
    assert not closure_guard_refuses(survivor_members=51, absorbed_members=50, cap=50)
    assert not closure_guard_refuses(survivor_members=500, absorbed_members=1, cap=50)


def test_slots_never_wake_before_the_earliest_retry() -> None:
    """A row backing off until 305 s with a 60 s interval wakes at 360 s, not 300 s."""
    assert next_slot(now_epoch_s=100.0, interval_s=60.0) == 2
    assert backoff_slot(now_epoch_s=100.0, interval_s=60.0, retry_after_s=305.0) == 6
    assert backoff_slot(now_epoch_s=100.0, interval_s=60.0, retry_after_s=300.0) == 5
    # a retry inside the next slot still waits for the next slot's start
    assert backoff_slot(now_epoch_s=100.0, interval_s=60.0, retry_after_s=110.0) == 2


def test_slot_targets_coalesce_within_an_interval() -> None:
    """One deterministic row per (deployment, interval, slot)."""
    first = identity_slot_target(deployment_id=_DEPLOYMENT, interval_s=60, slot=5)
    assert first == identity_slot_target(
        deployment_id=_DEPLOYMENT, interval_s=60.0, slot=5
    )
    assert first != identity_slot_target(
        deployment_id=_DEPLOYMENT, interval_s=60, slot=6
    )


def test_identity_readiness_bindings_are_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§10: the settings, release and question version are readiness
    bindings, so the LoCoMo Full-v48 identity pins them."""
    from rememberstack.profiles.selfhost import _model_bindings

    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    bindings = IdentityConvergenceSettings().bindings()
    assert set(bindings) == {
        "identity_convergence_model",
        "identity_pair_question_version",
        "identity_convergence_settings",
    }
    assert bindings.items() <= _model_bindings().items()


_SEEDED_AT = datetime(2026, 12, 6, tzinfo=UTC)


class _StubConvergence:
    """Scripted runs and statuses for the settle loop."""

    def __init__(
        self,
        *,
        runs: list[dict[str, int]],
        remaining: list[tuple[int, int]],
        target: str | None = "g",
        seeded_at: datetime | None = _SEEDED_AT,
    ):
        self._runs = runs
        self._remaining = remaining
        self._target = target
        self._seeded_at = seeded_at
        self.released = 0
        self.runs = 0

    def release_parked(self, *, deployment_id: UUID) -> int:
        del deployment_id
        self.released += 1
        return 2

    def run(self, *, deployment_id: UUID, meter: object, ignore_retry_after: bool):
        del deployment_id, meter
        assert ignore_retry_after is True
        from rememberstack.spine.identity_convergence import IdentityRunReport

        self.runs += 1
        report = IdentityRunReport(runs=1)
        for name, value in self._runs.pop(0).items():
            setattr(report, name, value)
        return report

    def status(self, *, deployment_id: UUID):
        del deployment_id
        from rememberstack.spine.identity_convergence import IdentityGenerationStatus
        from rememberstack.spine.identity_convergence import IdentityStatus
        from rememberstack.spine.identity_convergence import OUTCOMES

        # one entry per call (the check before the first run, then one per
        # run); the last entry repeats
        unparked, parked = (
            self._remaining.pop(0) if len(self._remaining) > 1 else self._remaining[0]
        )
        return IdentityStatus(
            requests=unparked + parked,
            oldest_age_s=None,
            remaining={"unparked": unparked, "parked": parked},
            error_codes={"identity_jev_model_unknown": unparked} if unparked else {},
            generation=IdentityGenerationStatus(
                target=self._target, seeded_at=self._seeded_at, this_process="g"
            ),
            current_guard_refusals={"hub": 1, "closure": 0},
            outcomes=dict.fromkeys(OUTCOMES, 0),
        )


def _settle(
    stub: _StubConvergence,
    *,
    until_settled: bool,
    retry_parked: bool,
    max_wait_s: float | None = None,
):
    from typing import cast

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.spine.identity_convergence import converge_identities
    from rememberstack.spine.identity_convergence import IdentityConvergence

    return converge_identities(
        convergence=cast(IdentityConvergence, stub),
        deployment_id=_DEPLOYMENT,
        meter=NoopCostMeter(),
        until_settled=until_settled,
        retry_parked=retry_parked,
        max_wait_s=1800.0 if max_wait_s is None else max_wait_s,
    )


def test_settle_repeats_until_nothing_remains() -> None:
    """§10: settled means every remaining count is zero; progress keeps the
    loop going; the report carries the §10 fields."""
    stub = _StubConvergence(
        runs=[{"completed": 3}, {"merges": 1}, {"completed": 1}],
        remaining=[(4, 0), (2, 0), (1, 0), (0, 0)],
    )
    result = _settle(stub, until_settled=True, retry_parked=True)
    assert result.settled and result.exit_code == 0
    assert result.report.runs == 3 and result.report.completed == 4
    assert result.released_parked == 2
    report = result.as_dict()
    assert report["remaining"] == {"unparked": 0, "parked": 0}
    assert report["stopped_because"] is None
    assert report["generation"] == {
        "target": "g",
        "seeded_at": _SEEDED_AT.isoformat(),
        "this_process": "g",
    }
    assert report["current_guard_refusals"] == {"hub": 1, "closure": 0}
    assert report["error_codes"] == {}
    assert set(report["verdicts"]) == {  # type: ignore[arg-type]
        "merged",
        "guard_merged",
        "guard_refused",
        "would_merge",
        "pair_different",
        "no_action",
    }
    assert "proposals" not in report


def test_settle_stops_on_parked_rows_and_on_no_progress() -> None:
    """Only parked rows left, or a run that changes nothing, exits non-zero."""
    parked = _settle(
        _StubConvergence(runs=[{"completed": 1}], remaining=[(3, 2), (0, 2)]),
        until_settled=True,
        retry_parked=False,
    )
    assert parked.stopped_because == "parked_work_remains"
    assert parked.exit_code == 1
    stuck = _settle(
        _StubConvergence(runs=[{"failed": 2}], remaining=[(2, 0)]),
        until_settled=True,
        retry_parked=False,
    )
    assert stuck.stopped_because == "no_progress"
    assert stuck.as_dict()["error_codes"] == {"identity_jev_model_unknown": 2}
    single = _settle(
        _StubConvergence(runs=[{"completed": 1}], remaining=[(5, 0)]),
        until_settled=False,
        retry_parked=False,
    )
    assert single.exit_code == 0 and not single.settled


def test_a_run_that_only_records_fresh_verdicts_is_progress() -> None:
    """§10: a run whose intake share ended before any taken request finished
    still made progress when it committed fresh verdicts: the next run answers
    those pairs from the cache. A run that asked but recorded nothing (an
    outage) is no progress."""
    recorded = _settle(
        _StubConvergence(
            runs=[{"pairs_asked": 3, "pairs_recorded": 3}, {"completed": 2}],
            remaining=[(2, 0), (2, 0), (0, 0)],
        ),
        until_settled=True,
        retry_parked=False,
    )
    assert recorded.settled and recorded.report.runs == 2
    assert recorded.as_dict()["pairs"]["recorded"] == 3  # type: ignore[index]
    asked_only = _settle(
        _StubConvergence(runs=[{"pairs_asked": 3, "failed": 2}], remaining=[(2, 0)]),
        until_settled=True,
        retry_parked=False,
    )
    assert asked_only.stopped_because == "no_progress"


def test_settle_stops_after_the_run_in_progress_once_max_wait_is_spent() -> None:
    """§10: continued progress past ``--max-wait-s`` stops with
    ``max_wait_exceeded`` after the run in progress; with time left the same
    progress keeps the loop going."""
    spent = _StubConvergence(
        runs=[{"completed": 1}, {"completed": 1}], remaining=[(5, 0), (4, 0)]
    )
    result = _settle(spent, until_settled=True, retry_parked=False, max_wait_s=0.0)
    assert result.stopped_because == "max_wait_exceeded"
    assert result.exit_code == 1 and not result.settled
    assert spent.runs == 1  # the run in progress finished, no further run
    assert result.as_dict()["remaining"] == {"unparked": 4, "parked": 0}
    control = _StubConvergence(
        runs=[{"completed": 1}, {"completed": 4}], remaining=[(5, 0), (4, 0), (0, 0)]
    )
    settled = _settle(control, until_settled=True, retry_parked=False)
    assert settled.stopped_because is None and settled.settled
    assert control.runs == 2


@pytest.mark.parametrize("target", [None, "another-generation"])
def test_settle_refuses_on_a_generation_mismatch(target: str | None) -> None:
    """§10: no target, or another one, refuses before releasing or taking any
    request, with ``generation_mismatch`` and a non-zero exit."""
    stub = _StubConvergence(runs=[], remaining=[(3, 1)], target=target)
    result = _settle(stub, until_settled=True, retry_parked=True)
    assert result.stopped_because == "generation_mismatch"
    assert result.exit_code == 1
    assert stub.released == 0 and stub.runs == 0
    assert result.as_dict()["generation"] == {
        "target": target,
        "seeded_at": _SEEDED_AT.isoformat(),
        "this_process": "g",
    }


def test_an_interrupted_seed_is_never_settled() -> None:
    """§9, §10: zero counts under a target whose seed has not completed are
    not settled (the seed may not have queued its first page): the settle
    stops with ``seed_incomplete`` and a non-zero exit, and once the seed is
    marked complete the same counts settle."""
    stub = _StubConvergence(runs=[{"completed": 0}], remaining=[(0, 0)], seeded_at=None)
    result = _settle(stub, until_settled=True, retry_parked=False)
    assert not result.settled
    assert result.stopped_because == "seed_incomplete"
    assert result.exit_code == 1
    assert result.as_dict()["settled"] is False
    seeded = _settle(
        _StubConvergence(runs=[{"completed": 0}], remaining=[(0, 0)]),
        until_settled=True,
        retry_parked=False,
    )
    assert seeded.settled and seeded.exit_code == 0


@pytest.mark.parametrize("concurrency", [1, 8])
def test_reverse_order_is_asked_only_after_valid_forward_same(concurrency: int) -> None:
    """The forward choice, including a low-scoring same, controls the reverse call."""
    from collections.abc import Mapping
    from typing import Any
    from typing import cast

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.spine.identity_convergence import _Root
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport

    def script(state: Mapping[str, Any]) -> Any:
        first, second = (state[side]["names"][0] for side in ("entity_a", "entity_b"))
        if first == "Invalid" or first == "Partner" and second == "Reverse failure":
            return ProviderInvalidResponseError("malformed")
        if first == "Different":
            return identity_answer(
                choice="different", p_same=0.01, p_different=0.96, p_insufficient=0.03
            )
        if first in {"Same", "Reverse failure"} or second == "Same":
            return identity_answer(
                choice="same", p_same=0.55, p_different=0.02, p_insufficient=0.43
            )
        return identity_answer(
            choice="insufficient", p_same=0.1, p_different=0.1, p_insufficient=0.8
        )

    jev = RecordingSystemOne(script=script)
    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=jev,
        wire_model="typesafe/jev-1.14",
        profile_refresher=None,
        embedding_model="embed",
        settings=IdentityConvergenceSettings(
            ask_both_orders=True, jev_concurrency=concurrency
        ),
    )
    names = [
        "Invalid",
        "Insufficient",
        "Different",
        "Same",
        "Reverse failure",
        "Partner",
    ]
    ids = {name: UUID(int=index) for index, name in enumerate(names, start=1)}
    roots = {
        ids[name]: _Root(
            entity_id=ids[name],
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            canonical_name=name,
            normalized_name=normalized_lemma(surface=name),
            profile_summary="p",
            profile_hash=f"h-{name}",
            profiled=True,
            members=(ids[name],),
        )
        for name in names
    }

    def entity(name: str) -> dict[str, object]:
        return {"names": [name], "profile": "p", "facts": [], "sources": []}

    keys = [canonical_pair(ids[name], ids["Partner"]) for name in names[:-1]]
    name_of = {value: name for name, value in ids.items()}
    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    verdicts, failures, stop, accounting = job._ask(  # pyright: ignore[reportPrivateUsage]
        keys=keys,
        roots=roots,
        states={
            key: render_state(
                entity_a=entity(name_of[key[0]]),
                entity_b=entity(name_of[key[1]]),
                linking=[],
            )
            for key in keys
        },
        decision_states={key: f"decision-{index}" for index, key in enumerate(keys)},
        meter=NoopCostMeter(),
        state=state,
    )
    calls = [
        (call.state["entity_a"]["names"][0], call.state["entity_b"]["names"][0])
        for call in jev.calls
    ]
    assert sorted(calls) == sorted(
        [(name, "Partner") for name in names[:-1]]
        + [("Partner", "Same"), ("Partner", "Reverse failure")]
    )
    assert {
        key: (verdict.answer.choice, verdict.orders_asked)
        for key, verdict in verdicts.items()
    } == {keys[1]: ("insufficient", 1), keys[2]: ("different", 1), keys[3]: ("same", 2)}
    assert verdicts[keys[2]].answer.p_different == 0.96
    assert verdicts[keys[3]].answer.p_same == 0.55
    assert stop is False and accounting is None
    assert failures == {
        keys[0]: "identity_jev_invalid_response",
        keys[4]: "identity_jev_invalid_response",
    }


def test_same_name_pair_evaluates_only_the_closure_guard() -> None:
    from typing import cast
    from unittest.mock import Mock

    from sqlalchemy.engine import Connection
    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.spine.identity_convergence import _GuardFacts
    from rememberstack.spine.identity_convergence import _Root
    from rememberstack.spine.identity_convergence import IdentityConvergence

    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=RecordingSystemOne(script=Mock(side_effect=AssertionError)),
        wire_model="typesafe/jev-1.14",
        profile_refresher=None,
        embedding_model="embed",
        settings=IdentityConvergenceSettings(max_closure_members=1),
    )
    connection = Mock(spec=Connection)
    roots = [
        _Root(
            entity_id=root,
            created_at=_T0,
            canonical_name=name,
            normalized_name=normalized_lemma(surface=name),
            profile_summary="p",
            profile_hash="hash",
            profiled=True,
            members=members,
        )
        for root, name, members in ((_A, "Dána", (_A, _C)), (_B, " dana ", (_B, _D)))
    ]
    assert job._guard(  # pyright: ignore[reportPrivateUsage]
        connection=connection,
        deployment_id=_DEPLOYMENT,
        survivor=roots[0],
        absorbed=roots[1],
    ) == _GuardFacts(kind="closure", survivor_value=2, absorbed_value=2, cap=1)
    connection.execute.assert_not_called()


def test_the_post_merge_refresh_raises_accounting_stops_on_an_outage_and_logs_others() -> (
    None
):
    """§7.3/§8.2 step 5: a ProviderAccountingError in the post-merge refresh
    parks the survivor's new request and reaches the worker boundary; an
    embedder outage is an outage of the run (no further merge or refresh
    starts) that backs off the survivor's new request; any other failure, a
    rejected input included, is only logged for the heal."""
    from collections.abc import Iterator
    from contextlib import contextmanager
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.model import ProviderAccountingError
    from rememberstack.model import ProviderCallError
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected
    from rememberstack.spine.identity_convergence import (
        _RunState,  # pyright: ignore[reportPrivateUsage]
    )
    from rememberstack.spine.identity_convergence import HEAL_UNAVAILABLE
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport
    from rememberstack.spine.identity_convergence import REFRESH_UNMETERED

    parks: list[dict[str, Any]] = []

    class _Connection:
        def execute(self, statement: object, parameters: dict[str, Any]) -> None:
            del statement
            parks.append(parameters)

    @contextmanager
    def generation_write(*, deployment_id: UUID) -> Iterator[_Connection]:
        del deployment_id
        yield _Connection()

    survivor = (uuid4(), 41)

    class _Failing:
        def __init__(self, error: Exception) -> None:
            self.error = error
            self.calls = 0

        def refresh_many(self, **kwargs: Any) -> Any:
            del kwargs
            self.calls += 1
            raise self.error

    def job(refresher: _Failing) -> IdentityConvergence:
        convergence = IdentityConvergence(
            engine=cast(Engine, None),
            systemone=RecordingSystemOne(script=lambda state: None),  # type: ignore[arg-type,return-value]
            wire_model="typesafe/jev-1.14",
            profile_refresher=refresher,  # type: ignore[arg-type]
            embedding_model="embed",
            settings=IdentityConvergenceSettings(),
        )
        convergence._generation_write = generation_write  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage,reportAttributeAccessIssue]
        return convergence

    def refresh(refresher: _Failing) -> _RunState:
        state = _RunState(
            report=IdentityRunReport(),
            meter=NoopCostMeter(),
            deadline=math.inf,
            intake_deadline=math.inf,
        )
        job(refresher)._refresh_after_merge(  # pyright: ignore[reportPrivateUsage]
            deployment_id=uuid4(),
            targets=(survivor[0],),
            merge_id=uuid4(),
            survivor=survivor,
            state=state,
        )
        return state

    accounting = _Failing(ProviderAccountingError("usage missing"))
    with pytest.raises(ProviderAccountingError):
        refresh(accounting)
    assert [(p["entity_id"], p["seq"], p["code"]) for p in parks] == [
        (survivor[0], survivor[1], REFRESH_UNMETERED)
    ]
    outage = _Failing(ProviderCallError("embedder down", status_code=503))
    out = refresh(outage)
    assert out.outage == HEAL_UNAVAILABLE
    assert out.failed == {survivor[0]: HEAL_UNAVAILABLE}
    assert out.seqs == {survivor[0]: survivor[1]}
    rejected = _Failing(
        ProviderEmbeddingInputRejected(code="embedding.input_rejected", status_code=400)
    )
    assert refresh(rejected).outage is None
    other = _Failing(RuntimeError("unexpected"))
    assert refresh(other).outage is None
    assert accounting.calls == outage.calls == rejected.calls == other.calls == 1
    assert len(parks) == 1


def test_the_refresh_after_an_explicit_change_logs_failures_and_raises_accounting(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """§8.4: after an explicit decision or unmerge commits, a failed refresh
    is logged with its code at ERROR and not raised (the queued, unprofiled
    roots are healed by the job); a ProviderAccountingError is raised."""
    import logging
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from rememberstack.model import ProviderAccountingError
    from rememberstack.ports.profile_refresher import ProfileRefresherPort
    from rememberstack.spine.identity_merges import refresh_after_identity_change

    class _Failing:
        def __init__(self, error: Exception) -> None:
            self.error = error
            self.calls: list[dict[str, Any]] = []

        def refresh_many(self, **kwargs: Any) -> None:
            self.calls.append(kwargs)
            raise self.error

    entity_ids = (uuid4(), uuid4())
    deployment_id = uuid4()

    def refresh(refresher: _Failing) -> None:
        refresh_after_identity_change(
            profile_refresher=cast(ProfileRefresherPort, refresher),
            deployment_id=deployment_id,
            entity_ids=entity_ids,
            meter=None,
            call_key="profile:unmerge:test",
        )

    other = _Failing(RuntimeError("embedder down"))
    with caplog.at_level(logging.ERROR, logger="rememberstack.spine.identity_merges"):
        refresh(other)  # not raised
    (record,) = [
        record
        for record in caplog.records
        if record.name == "rememberstack.spine.identity_merges"
    ]
    assert record.levelno == logging.ERROR
    assert getattr(record, "error_code", None) == "identity_explicit_refresh_failed"
    assert record.exc_info is not None and record.exc_info[1] is other.error
    assert other.calls == [
        {
            "deployment_id": deployment_id,
            "entity_ids": entity_ids,
            "meter": None,
            "call_key": "profile:unmerge:test",
        }
    ]
    caplog.clear()
    accounting = _Failing(ProviderAccountingError("usage missing"))
    with pytest.raises(ProviderAccountingError):
        refresh(accounting)
    assert len(accounting.calls) == 1
    assert not [
        record
        for record in caplog.records
        if record.name == "rememberstack.spine.identity_merges"
    ]


def test_a_rejected_embedding_input_backs_off_only_its_entity() -> None:
    """§4.2 step 2: when the embedder rejects one input of a multi-entity
    heal, each entity is healed alone, so only the rejected one backs off."""
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport
    from rememberstack.spine.profile_refresher import ProfileRefreshResult

    good, bad, other = uuid4(), uuid4(), uuid4()

    class _Rejecting:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []

        def refresh_many(self, **kwargs: Any) -> Any:
            ids = tuple(kwargs["entity_ids"])
            self.calls.append(ids)
            if bad in ids:
                raise ProviderEmbeddingInputRejected(
                    code="embedding.input_rejected", status_code=400
                )
            return [
                ProfileRefreshResult(
                    entity_id=entity_id,
                    updated=True,
                    has_evidence=True,
                    input_hash="h",
                    salient_facts=(),
                )
                for entity_id in ids
            ]

    refresher = _Rejecting()
    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=RecordingSystemOne(script=lambda state: None),  # type: ignore[arg-type,return-value]
        wire_model="typesafe/jev-1.14",
        profile_refresher=refresher,  # type: ignore[arg-type]
        embedding_model="embed",
        settings=IdentityConvergenceSettings(),
    )
    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    state.taken.update({good, bad, other})
    job._heal(  # pyright: ignore[reportPrivateUsage]
        deployment_id=uuid4(), entity_ids=(good, bad, other), state=state
    )
    assert refresher.calls == [(good, bad, other), (good,), (bad,), (other,)]
    assert state.failed == {bad: "identity_heal_rejected"}
    assert state.report.healed == 2


def test_the_heal_refreshes_one_embedding_batch_at_a_time() -> None:
    """§4.2 step 2: the heal calls the refresher once per
    ``PROFILE_EMBED_BATCH_SIZE`` chunk; a rejected input is retried entity by
    entity within its own chunk only, so committed chunks are not re-checked
    and keep their results."""
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport
    from rememberstack.spine.profile_refresher import PROFILE_EMBED_BATCH_SIZE
    from rememberstack.spine.profile_refresher import ProfileRefreshResult

    size = PROFILE_EMBED_BATCH_SIZE
    entity_ids = tuple(uuid4() for _ in range(2 * size + 2))
    bad = entity_ids[size + 3]  # in the second chunk

    class _Rejecting:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []
            self.call_keys: list[str] = []

        def refresh_many(self, **kwargs: Any) -> Any:
            ids = tuple(kwargs["entity_ids"])
            self.calls.append(ids)
            self.call_keys.append(kwargs["call_key"])
            if bad in ids:
                raise ProviderEmbeddingInputRejected(
                    code="embedding.input_rejected", status_code=400
                )
            return [
                ProfileRefreshResult(
                    entity_id=entity_id,
                    updated=True,
                    has_evidence=True,
                    input_hash="h",
                    salient_facts=(),
                )
                for entity_id in ids
            ]

    refresher = _Rejecting()
    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=RecordingSystemOne(script=lambda state: None),  # type: ignore[arg-type,return-value]
        wire_model="typesafe/jev-1.14",
        profile_refresher=refresher,  # type: ignore[arg-type]
        embedding_model="embed",
        settings=IdentityConvergenceSettings(),
    )
    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    state.taken.update(entity_ids)
    job._heal(  # pyright: ignore[reportPrivateUsage]
        deployment_id=uuid4(), entity_ids=entity_ids, state=state
    )
    first, second, third = (
        entity_ids[:size],
        entity_ids[size : 2 * size],
        entity_ids[2 * size :],
    )
    assert refresher.calls == [
        first,
        second,
        *((entity_id,) for entity_id in second),
        third,
    ]
    assert len(set(refresher.call_keys)) == len(refresher.call_keys)
    assert state.failed == {bad: "identity_heal_rejected"}
    assert state.report.healed == len(entity_ids) - 1


def test_a_rejected_lone_heal_is_not_asked_twice() -> None:
    """A single-entity chunk whose input is rejected fails at once."""
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport

    calls: list[Any] = []

    class _Rejecting:
        def refresh_many(self, **kwargs: Any) -> Any:
            calls.append(kwargs["entity_ids"])
            raise ProviderEmbeddingInputRejected(
                code="embedding.input_too_large", status_code=400
            )

    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=RecordingSystemOne(script=lambda state: None),  # type: ignore[arg-type,return-value]
        wire_model="typesafe/jev-1.14",
        profile_refresher=_Rejecting(),  # type: ignore[arg-type]
        embedding_model="embed",
        settings=IdentityConvergenceSettings(),
    )
    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    lone = uuid4()
    job._heal(  # pyright: ignore[reportPrivateUsage]
        deployment_id=uuid4(), entity_ids=(lone,), state=state
    )
    assert len(calls) == 1
    assert state.failed == {lone: "identity_heal_rejected"}


@pytest.mark.parametrize(
    ("status_code", "outage"),
    [
        (None, True),
        (408, True),
        (429, True),
        (500, True),
        (503, True),
        (529, True),
        (401, True),
        (402, True),
        (403, True),
        (404, True),
        (400, False),
        (413, False),
        (422, False),
    ],
)
def test_jev_outages_are_everything_but_a_refusal_of_the_request(
    status_code: int | None, outage: bool
) -> None:
    """§7.3: only an outage stops the run and backs off without counting."""
    from rememberstack.model import ProviderCallError
    from rememberstack.spine.identity_convergence import jev_unavailable

    error = ProviderCallError("failed", status_code=status_code)
    assert jev_unavailable(error=error) is outage


@pytest.mark.parametrize(
    ("status_code", "body", "unknown"),
    [
        (
            404,
            '{"error": {"message": "The model `jev-9.9.0` does not exist",'
            ' "code": "model_not_found"}}',
            True,
        ),
        (404, '{"error": {"message": "Model typesafe/jev-9.9 not found"}}', True),
        (404, '{"detail": "unknown model jev-9.9.0"}', True),
        (404, "Not Found", False),
        (
            404,
            '{"error": {"message": "No endpoints found matching your data policy"}}',
            False,
        ),
        (400, '{"error": {"message": "The model `jev-9.9.0` does not exist"}}', False),
        (None, "model not found", False),
        # OpenRouter's wording for an unknown model id: a 400
        (
            400,
            '{"error": {"message": "typesafe/jev-9.9 is not a valid model ID",'
            ' "code": 400}}',
            True,
        ),
        (400, '{"error": {"message": "Invalid model: jev-9.9.0"}}', True),
        (404, '{"error": {"message": "typesafe/jev-9.9 is NOT A VALID MODEL"}}', True),
        # an unrelated 400 stays a refusal of the pair
        (400, '{"error": {"message": "Invalid JSON in the request body"}}', False),
        (400, '{"error": {"message": "context length exceeded for model"}}', False),
    ],
)
def test_a_404_naming_the_model_unknown_is_its_own_outage_code(
    status_code: int | None, body: str, unknown: bool
) -> None:
    """§7.3: a 404 saying the model does not exist, or a 400 or 404 saying
    the model id is not valid, is ``identity_jev_model_unknown``; every other
    404 stays a plain outage and every other 400 a refusal of the pair."""
    from rememberstack.adapters.typesafe import TypeSafeProviderError
    from rememberstack.spine.identity_convergence import JEV_MODEL_UNKNOWN
    from rememberstack.spine.identity_convergence import jev_model_unknown
    from rememberstack.spine.identity_convergence import jev_unavailable

    error = TypeSafeProviderError(
        "TypeSafe route failure",
        status_code=status_code,
        model_unknown=status_code is not None
        and reports_unknown_model(
            status_code=status_code,
            body=json.loads(body) if body.startswith("{") else body,
        ),
    )
    assert JEV_MODEL_UNKNOWN == "identity_jev_model_unknown"
    assert jev_model_unknown(error=error) is unknown
    if status_code == 404:
        assert jev_unavailable(error=error) is True  # an outage either way


@pytest.mark.parametrize(
    ("status_code", "body", "code", "stops"),
    [
        (400, '{"error": {"code": "model_not_found"}}', "identity_jev_rejected", False),
        (
            503,
            '{"error": {"code": "model_not_found"}}',
            "identity_jev_unavailable",
            True,
        ),
        (
            404,
            '{"error": {"code": "model_not_found"}}',
            "identity_jev_model_unknown",
            True,
        ),
        (
            400,
            '{"error": {"message": "typesafe/jev-1.14 is not a valid model ID"}}',
            "identity_jev_model_unknown",
            True,
        ),
    ],
)
def test_a_refused_jev_call_fails_only_its_pair(
    status_code: int, body: str, code: str, stops: bool
) -> None:
    """§7.3: a refusal of the request (400) fails that pair alone and the run goes on; an
    outage, including an unknown model (a 404 naming it unknown, or a 400 saying the
    model id is not valid), stops submitting."""
    from collections.abc import Mapping
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.model import ProviderCallError
    from rememberstack.spine.identity_convergence import _Root
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport

    def script(state: Mapping[str, Any]) -> Any:
        names = {state["entity_a"]["names"][0], state["entity_b"]["names"][0]}
        if "Bad" in names:
            return ProviderCallError(
                "Jev route failure",
                status_code=status_code,
                model_unknown=reports_unknown_model(
                    status_code=status_code, body=json.loads(body)
                ),
            )
        return identity_answer(
            choice="insufficient", p_same=0.1, p_different=0.1, p_insufficient=0.8
        )

    jev = RecordingSystemOne(script=script)
    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=jev,
        wire_model="typesafe/jev-1.14",
        profile_refresher=None,
        embedding_model="embed",
        settings=IdentityConvergenceSettings(ask_both_orders=False, jev_concurrency=1),
    )
    names = ["Bad", "Caroline", "Carolina"]
    ids = {name: uuid4() for name in names}
    roots = {
        ids[name]: _Root(
            entity_id=ids[name],
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            canonical_name=name,
            normalized_name=normalized_lemma(surface=name),
            profile_summary="p",
            profile_hash=f"h-{name}",
            profiled=True,
            members=(ids[name],),
        )
        for name in names
    }
    keys = [
        canonical_pair(ids["Bad"], ids["Caroline"]),
        canonical_pair(ids["Caroline"], ids["Carolina"]),
    ]
    name_of = {value: name for name, value in ids.items()}
    # the failing pair is submitted first
    keys.sort(key=lambda key: "Bad" not in {name_of[key[0]], name_of[key[1]]})

    def entity(name: str) -> dict[str, object]:
        return {"names": [name], "profile": "p", "facts": [], "sources": []}

    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    verdicts, failures, stop, accounting = job._ask(  # pyright: ignore[reportPrivateUsage]
        keys=keys,
        roots=roots,
        states={
            key: render_state(
                entity_a=entity(name_of[key[0]]),
                entity_b=entity(name_of[key[1]]),
                linking=[],
            )
            for key in keys
        },
        decision_states={key: f"decision-{index}" for index, key in enumerate(keys)},
        meter=NoopCostMeter(),
        state=state,
    )
    assert failures == {keys[0]: code}
    assert stop is stops and accounting is None
    assert set(verdicts) == (set() if stops else {keys[1]})


def test_the_in_flight_check_reads_only_writers_of_this_database() -> None:
    """§4.1: a writer counts only when its backend is connected to this
    database; prepared transactions are not counted."""
    from rememberstack.spine.identity_convergence import _WRITERS_IN_FLIGHT

    sql = " ".join(str(_WRITERS_IN_FLIGHT).split())
    assert "JOIN pg_stat_activity a ON a.pid = l.pid" in sql
    assert "a.datname = current_database()" in sql
    assert "l.locktype = 'transactionid'" in sql and "l.granted" in sql
    assert "l.pid <> pg_backend_pid()" in sql
    assert "pg_prepared_xacts" not in sql


def test_an_unexpected_call_error_is_raised_after_every_call_in_flight_is_metered() -> (
    None
):
    """§7.3: a programming error from one call stops submissions; the calls
    already in flight are collected and metered under their call keys first,
    and the error is returned to be raised after the writes."""
    from collections.abc import Mapping
    import threading
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.spine.identity_convergence import _Root
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport

    class _Meter:
        def __init__(self) -> None:
            self.keys: list[str] = []

        def record(self, **kwargs: Any) -> None:
            self.keys.append(kwargs["call_key"])

    failed = threading.Event()

    def script(state: Mapping[str, Any]) -> Any:
        names = {state["entity_a"]["names"][0], state["entity_b"]["names"][0]}
        if "Bug" in names:
            failed.set()
            return RuntimeError("a programming error")
        # in flight until the error is returned, so no slot frees before it
        assert failed.wait(10)
        return identity_answer(
            choice="insufficient", p_same=0.1, p_different=0.1, p_insufficient=0.8
        )

    jev = RecordingSystemOne(script=script)
    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=jev,
        wire_model="typesafe/jev-1.14",
        profile_refresher=None,
        embedding_model="embed",
        settings=IdentityConvergenceSettings(jev_concurrency=3, ask_both_orders=False),
    )
    names = ["Bug", "Anna", "Bella", "Cara", "Dora"]
    ids = {name: uuid4() for name in names}
    roots = {
        ids[name]: _Root(
            entity_id=ids[name],
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            canonical_name=name,
            normalized_name=normalized_lemma(surface=name),
            profile_summary="p",
            profile_hash=f"h-{name}",
            profiled=True,
            members=(ids[name],),
        )
        for name in names
    }
    keys = [
        canonical_pair(ids["Bug"], ids["Anna"]),
        canonical_pair(ids["Anna"], ids["Bella"]),
        canonical_pair(ids["Bella"], ids["Cara"]),
        canonical_pair(ids["Cara"], ids["Dora"]),
    ]
    name_of = {value: name for name, value in ids.items()}

    def entity(name: str) -> dict[str, object]:
        return {"names": [name], "profile": "p", "facts": [], "sources": []}

    meter = _Meter()
    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    verdicts, failures, stop, raise_after = job._ask(  # pyright: ignore[reportPrivateUsage]
        keys=keys,
        roots=roots,
        states={
            key: render_state(
                entity_a=entity(name_of[key[0]]),
                entity_b=entity(name_of[key[1]]),
                linking=[],
            )
            for key in keys
        },
        decision_states={key: f"decision-{index}" for index, key in enumerate(keys)},
        meter=meter,  # type: ignore[arg-type]
        state=state,
    )
    assert isinstance(raise_after, RuntimeError)
    assert len(jev.calls) == 3  # the fourth pair is never submitted
    assert set(verdicts) == set(keys[1:3])  # both in-flight calls were collected
    assert len(meter.keys) == 2 and len(set(meter.keys)) == 2
    assert failures == {} and stop is False


def test_an_embedder_outage_backs_off_uncounted_and_opens_no_further_heal() -> None:
    """§4.2 step 2: an embedder outage during a heal is an outage of the run:
    the chunk's requests record ``identity_heal_unavailable`` (uncounted),
    the run's outage is set, and no further chunk is healed."""
    from typing import Any
    from typing import cast
    from uuid import uuid4

    from sqlalchemy.engine import Engine

    from rememberstack.adapters.testing import NoopCostMeter
    from rememberstack.adapters.testing import RecordingSystemOne
    from rememberstack.model import ProviderCallError
    from rememberstack.spine.identity_convergence import _RunState
    from rememberstack.spine.identity_convergence import IdentityConvergence
    from rememberstack.spine.identity_convergence import IdentityRunReport
    from rememberstack.spine.profile_refresher import PROFILE_EMBED_BATCH_SIZE

    calls: list[tuple[Any, ...]] = []

    class _Down:
        def refresh_many(self, **kwargs: Any) -> Any:
            calls.append(tuple(kwargs["entity_ids"]))
            raise ProviderCallError("embedder down", status_code=503)

    job = IdentityConvergence(
        engine=cast(Engine, None),
        systemone=RecordingSystemOne(script=lambda state: None),  # type: ignore[arg-type,return-value]
        wire_model="typesafe/jev-1.14",
        profile_refresher=_Down(),  # type: ignore[arg-type]
        embedding_model="embed",
        settings=IdentityConvergenceSettings(),
    )
    state = _RunState(
        report=IdentityRunReport(),
        meter=NoopCostMeter(),
        deadline=math.inf,
        intake_deadline=math.inf,
    )
    entity_ids = tuple(uuid4() for _ in range(PROFILE_EMBED_BATCH_SIZE + 1))
    state.taken.update(entity_ids)
    job._heal(  # pyright: ignore[reportPrivateUsage]
        deployment_id=uuid4(), entity_ids=entity_ids, state=state
    )
    assert calls == [entity_ids[:PROFILE_EMBED_BATCH_SIZE]]  # no second chunk
    assert state.outage == "identity_heal_unavailable"
    assert state.failed == dict.fromkeys(
        entity_ids[:PROFILE_EMBED_BATCH_SIZE], "identity_heal_unavailable"
    )
