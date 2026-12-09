"""D167 recognition T4 calibration on the D166 harness (identity design §3.2, §3.4).

The fixture (``recognition.jsonl.gz``) holds recognition cases in the
labelled-fixture format of D166 slice 5 (``recognition_cases``). This module
adds what recognition needs on top of the D166 harness, whose JSONL I/O,
vote merging, endpoint and served-model checks and Wilson bound it reuses:

- ``score``: production's T3 for every case (the deployment's embedding
  model; mention input against each candidate's profile input), which fixes
  candidate order in the rendered T4 state;
- ``refresh_routing``: rebuild routing and the T4 state from saved T3 scores
  without provider calls;
- ``run``: the paid T4 run, one Jev call per T4-reaching case through the
  shared recognition question (``spine/recognition_question.py``);
- ``analyze``: the smallest ``t4_match_accept`` whose Wilson 95 % lower bound
  on committed T4 match precision is at least 0.97 with no hard-canary false
  match, chosen from the cases that reach T4 only; then, separately at that
  threshold, the whole cascade's pooled precision and canary check; plus
  recognition recall and the curve.
"""

from collections import Counter
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
from typing import Any

from benchmarks.d166_calibration.analyze import wilson_lower_bound
from benchmarks.d166_calibration.fixture import duplicate_pair_ids
from benchmarks.d166_calibration.fixture import estimate_spend
from benchmarks.d166_calibration.fixture import historical_locomo_source
from benchmarks.d166_calibration.fixture import labelling_state_sha256
from benchmarks.d166_calibration.fixture import remerge_embedded_labels
from benchmarks.d166_calibration.recognition_cases import blocking
from benchmarks.d166_calibration.recognition_cases import is_canary
from benchmarks.d166_calibration.run import answer_route
from benchmarks.d166_calibration.run import Route
from benchmarks.d166_calibration.run import route_title
from benchmarks.d166_calibration.run import RunRefusedError
from benchmarks.d166_calibration.run import state_sha256
from benchmarks.d166_calibration.run import wire_model
from benchmarks.locomo.dataset import DATASET_SHA256
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.core.entity_profile_input import mention_profile_embedding_input
from rememberstack.eval.resolution import PRECISION_FLOOR
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.ports.systemone import jev_served_as_requested
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine.profile_refresher import profile_summary
from rememberstack.spine.recognition_question import NEW
from rememberstack.spine.recognition_question import recognition_question
from rememberstack.spine.recognition_question import RECOGNITION_QUESTION_VERSION
from rememberstack.spine.recognition_question import recognition_request
from rememberstack.spine.recognition_question import RecognitionAnswer
from rememberstack.spine.recognition_question import RecognitionCandidate
from rememberstack.spine.recognition_question import RecognitionRequest
from rememberstack.spine.recognition_question import UNSURE
from rememberstack.spine.recognition_question import validate_recognition_answer
from rememberstack.spine.resolver import RESOLVER_VERSION
from rememberstack.workers.p1 import P1Settings

FIXTURE = Path(__file__).with_name("recognition.jsonl.gz")

EMBEDDING_MODEL = str(P1Settings.model_fields["embedding_model"].default)
"""The deployment's embedding model, whose cosines are production's T3."""

MATCH_PRECISION_FLOOR = 0.97
QUOTAS = {"cases": 300, "same": 150, "different": 100, "multi": 50}
"""Labelled T4-reaching cases §3.4 requires: in all, ``same``, hard
``different`` and multi-candidate snapshots."""

CURVE_POINTS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95)
"""Thresholds the published precision/recall curve always shows."""


class RecognitionRefusedError(ValueError):
    """The fixture or answers cannot be scored, run or analysed as asked."""


# --- T3 and the rendered state ---------------------------------------------------


Embed = Callable[[Sequence[str]], Sequence[Sequence[float]]]


def score(
    *, records: Sequence[Mapping[str, Any]], embed: Embed, model: str
) -> list[dict[str, Any]]:
    """Production's T3 for every case, then its routing and T4 state.

    As ``CascadeResolver._t3_scores`` does: when no candidate has a profile,
    nothing is embedded and every gate is ``profile_missing``; otherwise the
    mention input (name and claim) is scored against each profiled
    candidate's profile input by cosine. Texts are embedded once each, in
    batches, with the deployment's embedding model.
    """
    texts: dict[str, None] = {}
    for record in records:
        if any(c["facts"] for c in record["candidates"]):
            texts[_mention_input(record)] = None
            for c in record["candidates"]:
                if c["facts"]:
                    texts[_profile_input(c)] = None
    ordered = list(texts)
    vectors: dict[str, Sequence[float]] = {}
    for start in range(0, len(ordered), 64):
        batch = ordered[start : start + 64]
        vectors.update(zip(batch, embed(batch), strict=True))
    scored = []
    for record in records:
        scores: dict[str, float] = {}
        if any(c["facts"] for c in record["candidates"]):
            mention = vectors[_mention_input(record)]
            for c in record["candidates"]:
                if c["facts"]:
                    scores[c["key"]] = _cosine(vectors[_profile_input(c)], mention)
        scored.append({**record, "t3": {"model": model, "scores": scores}})
    return refresh_routing(records=scored)


def refresh_routing(*, records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Rebuild routing and request state using the fixture's existing scores."""
    return [
        {**record, "routing": routing(record=record), "state": render(record).state}
        for record in records
    ]


def _mention_input(record: Mapping[str, Any]) -> str:
    return mention_profile_embedding_input(
        name=record["mention"]["name"], claim_context=record["mention"]["claim"]
    )


def _profile_input(c: Mapping[str, Any]) -> str:
    return entity_profile_embedding_input(
        canonical_name=c["canonical_name"],
        profile_summary=c["profile"],
        salient_facts=tuple(c["facts"]),
    )


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    return dot / math.sqrt(math.fsum(x * x for x in a) * math.fsum(y * y for y in b))


def render(record: Mapping[str, Any]) -> RecognitionRequest:
    """The exact T4 request production would send for this case."""
    if record.get("t3") is None:
        raise RecognitionRefusedError(f"{record['pair_id']} has no T3 scores yet")
    scores: Mapping[str, float] = record["t3"]["scores"]
    return recognition_request(
        mention=record["mention"]["name"],
        claim=record["mention"]["claim"],
        mention_source=record.get("mention_source"),
        candidates=[
            RecognitionCandidate(
                key=c["key"],
                canonical_name=c["canonical_name"],
                aliases=tuple(c["aliases"]),
                profile=c["profile"],
                facts=tuple(c["facts"]),
                t3_score=scores.get(c["key"]),
                t3_gate="scored" if c["key"] in scores else "profile_missing",
                sources=tuple(c.get("sources", ())),
            )
            for c in record["candidates"]
        ],
    )


def routing(*, record: Mapping[str, Any]) -> str:
    """Mint names-only cases without a call and ask T4 about the rest (D176)."""
    return "names_only" if render(record).names_only else "T4"


def is_multi(record: Mapping[str, Any]) -> bool:
    """A multi-candidate snapshot: more than one candidate Jev may choose."""
    return len([o for o in render(record).options if o not in (NEW, UNSURE)]) > 1


def stale_cases(*, records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Cases whose stored fields are not what the case itself gives now.

    The state must be what the shared question renders, the T3 scores the
    deployment's embedding model's, and the routing, blocking tiers, canary
    and multi-candidate flags what production's rules derive from the
    mention and candidates; the analysis relies on them.
    """
    stale = []
    for record in records:
        tiers = blocking(
            mention=record["mention"]["name"], candidates=record["candidates"]
        )
        if (
            record.get("question_version") != RECOGNITION_QUESTION_VERSION
            or record.get("state") is None
            or record["t3"]["model"] != EMBEDDING_MODEL
            or tiers is None
            or [c["blocking_tier"] for c in record["candidates"]]
            != [tier for tier, _ in tiers]
            or json.dumps(render(record).state) != json.dumps(record["state"])
            or record.get("routing") != routing(record=record)
            or record.get("canary")
            != is_canary(
                mention=record["mention"]["name"], candidates=record["candidates"]
            )
            or record.get("multi") != is_multi(record)
        ):
            stale.append(str(record["pair_id"]))
    return stale


def duplicate_requests(*, records: Sequence[Mapping[str, Any]]) -> list[str]:
    """T4 cases rendering a request another T4 case already renders.

    Jev would answer one request twice, and the bound would count it twice.
    """
    seen: set[str] = set()
    found = []
    for record in records:
        if record["routing"] != "T4":
            continue
        request = json.dumps(record["state"], sort_keys=True)
        if request in seen:
            found.append(str(record["pair_id"]))
        seen.add(request)
    return found


# --- labelling -------------------------------------------------------------------


def labelling_view(record: Mapping[str, Any]) -> dict[str, Any]:
    """Everything a labeller of a real case is shown, and so what its vote's
    hash covers: the mention, the candidates' evidence, the source of each
    claim and fact, and the pinned LoCoMo conversation they come from."""
    return {
        "mention": record["mention"],
        **(
            {"mention_source": record["mention_source"]}
            if "mention_source" in record
            else {}
        ),
        "candidates": [
            {
                "key": c["key"],
                "name": c["canonical_name"],
                "aliases": c["aliases"],
                "facts": c["facts"],
                "profile": c["profile"],
                **({"sources": c["sources"]} if "sources" in c else {}),
            }
            for c in record["candidates"]
        ],
        "claim_source": record["context"]["claim_source"],
        "candidate_sources": record["context"]["candidate_sources"],
        "conversation": {
            "store": record["source"]["store"],
            "dataset_sha256": DATASET_SHA256,
        },
    }


def labelling_states(*, record: Mapping[str, Any]) -> set[str]:
    """Accept the current view and the exact D167 evidence when recoverable."""
    view = labelling_view(record)
    allowed = {labelling_state_sha256(view)}
    try:
        historical = _historical_labelling_view(view)
    except ValueError:
        return allowed
    if historical is not None:
        allowed.add(labelling_state_sha256(historical))
    return allowed


def _historical_labelling_view(view: Mapping[str, Any]) -> dict[str, Any] | None:
    store = view["conversation"]["store"]
    claim_source = view["claim_source"]
    candidate_sources = view["candidate_sources"]

    def provenance(source: Mapping[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in source.items() if key != "claim"}

    # D167 built the profile deterministically from the facts shown to voters.
    # Check that derivation and the duplicate provenance fields before omitting them.
    if ("title" in claim_source or "mention_source" in view) and view.get(
        "mention_source"
    ) != provenance(claim_source):
        return None
    candidates = []
    for candidate in view["candidates"]:
        facts = tuple(candidate["facts"])
        if candidate["profile"] != (
            profile_summary(salient_facts=facts) if facts else None
        ):
            return None
        sources = candidate_sources.get(candidate["key"], ())
        if (
            "sources" in candidate or any("title" in source for source in sources)
        ) and (candidate.get("sources") != [provenance(source) for source in sources]):
            return None
        candidates.append(
            {
                key: value
                for key, value in candidate.items()
                if key not in {"sources", "profile"}
            }
        )
    return {
        "mention": view["mention"],
        "candidates": candidates,
        "claim_source": historical_locomo_source(source=claim_source, store=store),
        "candidate_sources": {
            key: [
                historical_locomo_source(source=source, store=store)
                for source in sources
            ]
            for key, sources in candidate_sources.items()
        },
        "conversation": view["conversation"],
    }


def packets(*, records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One labelling packet per real case: view, sources and the view's hash."""
    return [
        {
            "pair_id": record["pair_id"],
            **labelling_view(record),
            "state_sha256": labelling_state_sha256(labelling_view(record)),
        }
        for record in records
        if record["source"]["kind"] == "store"
    ]


def correct_key(record: Mapping[str, Any]) -> str | None:
    """The labelled candidate of a ``same`` case; ``None`` for any other label.

    The case's ``correct`` key must name one of its candidates. A real case
    has one candidate, so when it is labelled ``same`` against its
    construction that candidate is the target; a multi-candidate ``same``
    case without an explicit target is refused.
    """
    if record.get("label") != "same":
        return None
    keys = [str(c["key"]) for c in record["candidates"]]
    target = record.get("correct")
    if target is None and len(keys) == 1:
        return keys[0]
    if target is None or str(target) not in keys:
        raise RecognitionRefusedError(
            f"{record['pair_id']} is labelled same but names no candidate of its own"
        )
    return str(target)


def check_labels(*, fixture: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Refuse a fixture whose labels do not follow from the votes it embeds.

    A real case keeps its votes as ``merge-labels`` folded them in: the two
    labellers, the adjudicator when they disagreed, then the cross-family
    labeller. Those votes are merged again against each case as it is now, so
    a vote given on another packet (a changed excerpt, say) or a label the
    merge would not give is refused; a synthetic case's label is its
    construction.
    """
    try:
        merged, _ = remerge_embedded_labels(
            fixture=fixture, allowed_states=labelling_states
        )
    except ValueError as error:
        raise RecognitionRefusedError(
            f"the embedded votes do not merge: {error}"
        ) from error
    for record, again in zip(fixture, merged, strict=True):
        if record.get("label") != again["label"]:
            raise RecognitionRefusedError(
                f"{record['pair_id']} is labelled {record.get('label')!r}; its "
                f"votes give {again['label']!r}"
            )
    return merged


def reuse_votes(
    *, records: Sequence[dict[str, Any]], historical: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Carry the real-case votes forward after a provenance-only rebuild."""
    duplicates = duplicate_pair_ids(records=historical)
    if duplicates:
        raise RecognitionRefusedError(f"duplicate historical case id {duplicates[0]}")
    old = {r["pair_id"]: r for r in historical if r["source"]["kind"] == "store"}
    real_ids = {r["pair_id"] for r in records if r["source"]["kind"] == "store"}
    if old.keys() != real_ids:
        raise RecognitionRefusedError(
            "the rebuilt fixture has a different set of real cases"
        )
    labelled = [
        {
            **r,
            "label": old[r["pair_id"]]["label"],
            "labels": old[r["pair_id"]]["labels"],
        }
        if r["source"]["kind"] == "store"
        else {**r, "label": r["expected"]}
        for r in records
    ]
    return check_labels(fixture=labelled)


# --- the paid run ---------------------------------------------------------------


def check_run(
    *,
    records: Sequence[Mapping[str, Any]],
    route: Route,
    release: str,
    max_calls: int | None,
) -> str:
    """Every refusal of a paid run; returns the wire model to ask."""
    model = wire_model(release=release, route=route)
    if max_calls is None or max_calls <= 0:
        raise RunRefusedError("the paid run needs a positive --max-calls")
    duplicates = duplicate_pair_ids(records=records)
    if duplicates:
        raise RunRefusedError(f"duplicate case ids, first {duplicates[0]}")
    stale = stale_cases(records=records)
    if stale:
        raise RunRefusedError(
            f"{len(stale)} case(s), first {stale[0]}, are not rendered by the "
            "current recognition question: check the fixture version, scores and routing"
        )
    repeated = duplicate_requests(records=records)
    if repeated:
        raise RunRefusedError(f"{repeated[0]} repeats another case's T4 request")
    return model


def run(
    *,
    records: Sequence[Mapping[str, Any]],
    client: SystemOnePort,
    route: Route,
    release: str,
    max_calls: int | None,
    answers_path: Path,
    provider_model: Callable[[], str | None] = lambda: None,
) -> dict[str, Any]:
    """Ask Jev once for every T4-reaching case, at most ``max_calls``, from scratch.

    An invalid answer is recorded and the run goes on; any other failure is
    raised after the answers already received are written, with the failed
    call's receipt when the provider billed it. ``provider_model`` gives the
    model the provider's last response body named (``None`` when it named
    none): the adapter's ``served_model`` falls back to the requested id, so
    only this shows which build answered.
    """
    model = check_run(
        records=records, route=route, release=release, max_calls=max_calls
    )
    limit = max_calls or 0
    calls = 0
    spent = Decimal(0)
    answers_path.parent.mkdir(parents=True, exist_ok=True)
    with answers_path.open("w", encoding="utf-8") as handle:
        for record in records:
            if record["routing"] != "T4":
                continue
            if calls >= limit:
                return {"calls": calls, "spent_usd": str(spent), "stopped": "max_calls"}
            calls += 1
            request = render(record)
            key = {
                "pair_id": record["pair_id"],
                "state_sha256": state_sha256(request.state),
                "release": release,
                "route": route,
                "requested_model": model,
                "question_version": RECOGNITION_QUESTION_VERSION,
            }
            try:
                answers, usage = client.evaluate(
                    model=model,
                    state=request.state,
                    questions=recognition_question(options=request.options),
                )
            except ProviderCallError as error:
                if error.usage is not None:
                    spent += error.usage.cost_usd
                    _write(
                        handle,
                        {
                            **key,
                            "error": str(error),
                            "status_code": error.status_code,
                            **_usage(usage=error.usage),
                            "provider_model": provider_model(),
                        },
                    )
                    if isinstance(error, ProviderInvalidResponseError):
                        continue
                raise
            spent += usage.cost_usd
            _write(
                handle,
                {
                    **key,
                    **_answer(answers=answers, options=request.options),
                    **_usage(usage=usage),
                    "provider_model": provider_model(),
                },
            )
    return {"calls": calls, "spent_usd": str(spent), "stopped": None}


def _write(handle: Any, row: Mapping[str, Any]) -> None:
    handle.write(json.dumps(row) + "\n")
    handle.flush()


def _answer(*, answers: Mapping[str, Any], options: Sequence[str]) -> dict[str, Any]:
    """The validated answer, or the validation error with the raw answer."""
    try:
        answer = validate_recognition_answer(answers=answers, options=options)
    except ProviderInvalidResponseError as error:
        return {"error": str(error), "raw": answers.get("recognition")}
    return {"choice": answer.choice, "probabilities": answer.probabilities}


def _usage(*, usage: ProviderCallUsage) -> dict[str, Any]:
    return {
        "served_model": usage.model_name,
        "tokens_in": usage.tokens_in,
        "tokens_out": usage.tokens_out,
        "cost_usd": str(usage.cost_usd),
    }


def estimate(
    *, records: Sequence[Mapping[str, Any]], model: str, route: Route = "typesafe"
) -> dict[str, Any]:
    """Jev calls and spend for one call per T4-reaching case."""
    sizes = []
    for record in records:
        if record["routing"] != "T4":
            continue
        request = render(record)
        sizes.append(
            len(
                json.dumps(
                    {
                        "model": model,
                        "state": request.state,
                        "questions": recognition_question(options=request.options),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
        )
    return {
        "cases": len(records),
        "calls": len(sizes),
        "routing": dict(Counter(record["routing"] for record in records)),
        "model": model,
        **estimate_spend(sizes=sizes, route=route),
    }


# --- analysis --------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    """One labelled T4-reaching case and its validated answer."""

    record: Mapping[str, Any]
    answer: RecognitionAnswer
    handles: Mapping[str, str]

    @property
    def committed(self) -> str | None:
        """The candidate key Jev chose, or ``None`` for NEW and UNSURE."""
        if self.answer.choice in (NEW, UNSURE):
            return None
        return self.handles[self.answer.choice]

    @property
    def correct(self) -> bool:
        return self.committed is not None and self.committed == correct_key(self.record)


@dataclass(frozen=True)
class AtThreshold:
    """The T4 decisions one threshold makes, and the cascade around them."""

    threshold: float
    committed: int
    correct: int
    canary_false: int
    lower_bound: float
    t4_recall: float
    pooled_committed: int
    pooled_correct: int
    pooled_canary_false: int
    recognition_recall: float

    @property
    def qualifies(self) -> bool:
        """§3.4, from the cases that reach T4 only: committed T4 matches have a
        Wilson lower bound of at least 0.97 and no hard-canary false match."""
        return self.lower_bound >= MATCH_PRECISION_FLOOR and self.canary_false == 0

    @property
    def cascade_holds(self) -> bool:
        """Whether the whole cascade clears the pooled precision and canary gates (§3.4)."""
        pooled = self.pooled_precision
        return (
            pooled is not None
            and pooled >= PRECISION_FLOOR
            and self.pooled_canary_false == 0
        )

    @property
    def pooled_precision(self) -> float | None:
        if not self.pooled_committed:
            return None
        return self.pooled_correct / self.pooled_committed


def at_threshold(
    *,
    asked: Sequence[Asked],
    t3: Sequence[Mapping[str, Any]],
    same_total: int,
    threshold: float,
) -> AtThreshold:
    """T4 matches at ``threshold`` and, pooled with T3's accepts, the cascade.

    ``t3`` holds historical labelled cases T3 accepted (each matches its sole
    candidate); ``same_total`` is every labelled ``same`` case, names-only
    included, the denominator of recognition recall.
    """
    chosen = [
        item
        for item in asked
        if item.committed is not None and item.answer.probability >= threshold
    ]
    correct = sum(item.correct for item in chosen)
    canary_false = sum(
        bool(item.record["canary"]) and not item.correct for item in chosen
    )
    t4_same = sum(correct_key(item.record) is not None for item in asked)
    t3_correct = sum(correct_key(record) is not None for record in t3)
    t3_canary_false = sum(
        bool(record["canary"]) and correct_key(record) is None for record in t3
    )
    return AtThreshold(
        threshold=threshold,
        committed=len(chosen),
        correct=correct,
        canary_false=canary_false,
        lower_bound=wilson_lower_bound(successes=correct, n=len(chosen)),
        t4_recall=correct / t4_same if t4_same else 0.0,
        pooled_committed=len(chosen) + len(t3),
        pooled_correct=correct + t3_correct,
        pooled_canary_false=canary_false + t3_canary_false,
        recognition_recall=(correct + t3_correct) / same_total if same_total else 0.0,
    )


def select_t4_match_accept(
    *, asked: Sequence[Asked], t3: Sequence[Mapping[str, Any]], same_total: int
) -> AtThreshold | None:
    """The smallest qualifying ``t4_match_accept``, or ``None``.

    Each distinct set of committed matches is evaluated at its lowest cutoff:
    the lowest probability of any committed choice, then the next float above
    each probability. The first whose T4 matches qualify is the smallest
    threshold; T3 never moves it. ``t3`` only fills in the cascade at it,
    which :attr:`AtThreshold.cascade_holds` gates separately.
    """
    scores = sorted(
        {item.answer.probability for item in asked if item.committed is not None}
    )
    cutoffs = scores[:1] + [math.nextafter(score, math.inf) for score in scores]
    for cutoff in cutoffs:
        found = at_threshold(
            asked=asked, t3=t3, same_total=same_total, threshold=cutoff
        )
        if found.committed and found.qualifies:
            return found
    return None


def analyze(
    *,
    fixture: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    release: str,
) -> dict[str, Any]:
    """Apply §3.4 to the labelled fixture and the run's answers.

    ``release`` is the pinned Jev release the record is for: every answer
    must have asked its wire id on the paid route, and one build of that id
    must have answered them all, as the provider reported it and the usage
    record names it. Labels must follow from the votes the fixture embeds.
    Answers are validated and graded against the request the case renders
    now, never against stored options or handles.
    """
    try:
        route = answer_route(rows)
        requested = wire_model(release=release, route=route or "typesafe")
    except RunRefusedError as error:
        raise RecognitionRefusedError(str(error)) from error
    duplicates = duplicate_pair_ids(records=fixture)
    if duplicates:
        raise RecognitionRefusedError(f"duplicate case ids, first {duplicates[0]}")
    stale = stale_cases(records=fixture)
    if stale:
        raise RecognitionRefusedError(
            f"{len(stale)} case(s), first {stale[0]}, are not rendered by the "
            "current recognition question"
        )
    repeated = duplicate_requests(records=fixture)
    if repeated:
        raise RecognitionRefusedError(
            f"{repeated[0]} repeats another case's T4 request"
        )
    check_labels(fixture=fixture)
    answered = Counter(str(row["pair_id"]) for row in rows)
    repeated = sorted(key for key, count in answered.items() if count > 1)
    if repeated:
        raise RecognitionRefusedError(f"{repeated[0]} was answered more than once")
    by_id = {str(record["pair_id"]): record for record in fixture}
    for row in rows:
        record = by_id.get(str(row["pair_id"]))
        if record is None or record["routing"] != "T4":
            raise RecognitionRefusedError(f"{row['pair_id']} is not a T4 case")
        if row["state_sha256"] != state_sha256(record["state"]):
            raise RecognitionRefusedError(
                f"{row['pair_id']} was asked on another state"
            )
        if row["question_version"] != RECOGNITION_QUESTION_VERSION:
            raise RecognitionRefusedError(
                f"{row['pair_id']} was asked with question {row['question_version']!r}"
            )
    for row in rows:
        if row["release"] != release:
            raise RecognitionRefusedError(
                f"{row['pair_id']} asked {row['release']!r}, not the pinned {release!r}"
            )
        if row.get("requested_model") != requested:
            raise RecognitionRefusedError(
                f"{row['pair_id']} did not ask {requested!r} on the {route} route"
            )
        reported = row.get("provider_model")
        reported_served = (
            f"typesafe/{reported}" if route == "typesafe" else str(reported)
        )
        if not isinstance(reported, str) or not jev_served_as_requested(
            served_model=reported_served, wire_model=requested
        ):
            raise RecognitionRefusedError(
                f"{row['pair_id']}: the provider did not report a build of "
                f"{requested!r} but {reported!r}"
            )
        if row["served_model"] != reported_served:
            raise RecognitionRefusedError(
                f"{row['pair_id']}: the usage record names {row['served_model']!r}, "
                f"not the provider's {reported!r}"
            )
    builds = sorted({str(row["provider_model"]) for row in rows})
    if len(builds) > 1:
        raise RecognitionRefusedError(f"answers come from several builds: {builds}")
    requests = {
        str(record["pair_id"]): render(record)
        for record in fixture
        if record["routing"] == "T4"
    }
    answers: dict[str, RecognitionAnswer] = {}
    invalid = 0
    for row in rows:
        if "choice" not in row:
            invalid += 1
            continue
        try:
            answers[str(row["pair_id"])] = validate_recognition_answer(
                answers={
                    "recognition": {
                        "choice": row["choice"],
                        "probabilities": row["probabilities"],
                    }
                },
                options=requests[str(row["pair_id"])].options,
            )
        except ProviderInvalidResponseError:
            invalid += 1
    labelled = [r for r in fixture if r.get("label") in ("same", "different")]
    t4_cases = [r for r in labelled if r["routing"] == "T4"]
    for record in labelled:
        correct_key(record)  # a same case must name one of its own candidates
    asked = [
        Asked(
            record=r,
            answer=answers[str(r["pair_id"])],
            handles=requests[str(r["pair_id"])].handles,
        )
        for r in t4_cases
        if str(r["pair_id"]) in answers
    ]
    same_total = sum(r["label"] == "same" for r in labelled)
    counts = {
        "cases": len(t4_cases),
        "same": sum(r["label"] == "same" for r in t4_cases),
        "different": sum(r["label"] == "different" for r in t4_cases),
        "multi": sum(bool(r["multi"]) for r in t4_cases),
    }
    multi_labels = Counter(str(r["label"]) for r in t4_cases if r["multi"])
    same_lemma_negatives = sum(
        item.record["label"] == "different"
        and any(c["blocking_tier"] == "T0" for c in item.record["candidates"])
        for item in asked
    )
    reasons = []
    pending = sum(r.get("label") is None for r in fixture)
    if pending:
        reasons.append(f"{pending} case(s) are unlabelled or await adjudication")
    for quota, minimum in QUOTAS.items():
        if counts[quota] < minimum:
            reasons.append(
                f"{counts[quota]} labelled T4-reaching {quota} case(s); {minimum} needed"
            )
    for label in ("same", "different"):
        if not multi_labels[label]:
            reasons.append(f"no labelled T4-reaching multi-candidate {label} case")
    if not same_lemma_negatives:
        reasons.append("no same-lemma (T0) negative canary was measured at T4")
    if len(asked) < len(t4_cases):
        reasons.append(
            f"{len(t4_cases) - len(asked)} labelled T4 case(s) lack a valid answer"
        )
    report: dict[str, Any] = {
        "release": release,
        "route": route,
        "embedding_model": EMBEDDING_MODEL,
        "requested_model": requested,
        "provider_model": builds[0] if builds else None,
        "rows": len(rows),
        "invalid": invalid,
        "routing": dict(
            sorted(Counter(f"{r['routing']}, {r['label']}" for r in labelled).items())
        ),
        "labels": dict(sorted(Counter(str(r.get("label")) for r in fixture).items())),
        "quotas": counts,
        "multi_labels": dict(sorted(multi_labels.items())),
        "same_lemma_negatives": same_lemma_negatives,
        "provisional": bool(reasons),
        "reasons": reasons,
        "same_total": same_total,
    }
    if reasons:
        return report
    selected = select_t4_match_accept(asked=asked, t3=[], same_total=same_total)
    points: list[float] = sorted(
        {*CURVE_POINTS, *([selected.threshold] if selected is not None else [])}
    )
    report.update(
        {
            "selected": selected,
            "published": selected is not None and selected.cascade_holds,
            "curve": [
                at_threshold(asked=asked, t3=[], same_total=same_total, threshold=p)
                for p in points
            ],
            "by_class": _by_class(asked=asked, selected=selected),
            "choices": dict(Counter(_choice_kind(item) for item in asked)),
            "false_matches": [
                {
                    "pair_id": item.record["pair_id"],
                    "label": item.record["label"],
                    "canary": bool(item.record["canary"]),
                    "probability": item.answer.probability,
                }
                for item in sorted(asked, key=lambda i: -i.answer.probability)
                if item.committed is not None and not item.correct
            ],
        }
    )
    return report


def _choice_kind(item: Asked) -> str:
    kind = "candidate" if item.committed is not None else item.answer.choice
    return f"{item.record['label']}, {kind}"


def _by_class(
    *, asked: Sequence[Asked], selected: AtThreshold | None
) -> dict[str, dict[str, int]]:
    """Per class and label: cases, committed and correct matches at the selection."""
    threshold = selected.threshold if selected is not None else math.inf
    table: dict[str, dict[str, int]] = {}
    for item in asked:
        key = f"{item.record['source']['class']}, {item.record['label']}"
        row = table.setdefault(key, {"cases": 0, "committed": 0, "correct": 0})
        row["cases"] += 1
        if item.committed is not None and item.answer.probability >= threshold:
            row["committed"] += 1
            row["correct"] += item.correct
    return dict(sorted(table.items()))


def markdown(
    *, report: Mapping[str, Any], fixture_sha256: str, answers_sha256: str
) -> str:
    """The ``benchmarks/d167.md`` results section for one calibration run."""
    lines = [
        f"### Calibration run, {date.today().isoformat()}",
        "",
        f"- Resolver `{RESOLVER_VERSION}`, question `{RECOGNITION_QUESTION_VERSION}`. "
        f"{route_title(report['route'])}, release `{report['release']}` asked as `{report['requested_model']}`; "
        f"every one of the {report['rows']} answers came from the provider-reported "
        f"build `{report['provider_model']}`; T3 scores from "
        f"`{report['embedding_model']}`.",
        f"- Fixture SHA-256 `{fixture_sha256}`; answers SHA-256 `{answers_sha256}`.",
        f"- Labels: {report['labels']}. Routing of labelled cases: {report['routing']}.",
        f"- Labelled T4-reaching cases: {report['quotas']} (quotas {QUOTAS}); "
        f"same-lemma negative canaries measured at T4: "
        f"{report['same_lemma_negatives']}; invalid answers: {report['invalid']}.",
    ]
    if report["provisional"]:
        lines += ["", "**Provisional.** No threshold is published:", ""]
        lines += [f"- {reason}" for reason in report["reasons"]]
        return "\n".join(lines) + "\n"
    selected: AtThreshold | None = report["selected"]
    lines += [""]
    if selected is None:
        lines.append(
            "**No threshold qualifies**: no `t4_match_accept` reaches a Wilson 95 % "
            "lower bound of 0.97 on committed T4 match precision with no hard-canary "
            "false match. D167 does not ship on this record."
        )
    else:
        bold = "**" if report["published"] else ""
        lines.append(
            f"{bold}`t4_match_accept` = `{selected.threshold!r}`{bold}: "
            f"{selected.correct} of {selected.committed} committed T4 matches correct, Wilson 95 % lower "
            f"bound {selected.lower_bound:.4f}, {selected.canary_false} hard-canary "
            f"false matches; T4 recall {selected.t4_recall:.2%}. Whole cascade (T3 "
            f"accepts and T4 matches): {selected.pooled_correct} of "
            f"{selected.pooled_committed} correct "
            f"(precision {_pct(selected.pooled_precision)}, floor {PRECISION_FLOOR:.0%}), "
            f"{selected.pooled_canary_false} canary false merges; recognition recall "
            f"{selected.recognition_recall:.2%} of {report['same_total']} `same` cases."
        )
        if not report["published"]:
            lines += [
                "",
                "**The whole cascade fails at this threshold** (pooled precision "
                f"floor {PRECISION_FLOOR:.0%}, zero canary false merges), so it is "
                "not published. D167 does not ship on this record.",
            ]
    lines += [
        "",
        "| `t4_match_accept` | T4 committed | Correct | Wilson 95 % LB | Canary false "
        "| T4 recall | Cascade precision | Recognition recall |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for point in report["curve"]:
        lines.append(
            f"| `{point.threshold!r}` | {point.committed} | {point.correct} "
            f"| {point.lower_bound:.4f} | {point.canary_false} | {point.t4_recall:.2%} "
            f"| {_pct(point.pooled_precision)} | {point.recognition_recall:.2%} |"
        )
    lines += [
        "",
        "| Class and label | T4 cases | Committed | Correct |",
        "| --- | ---: | ---: | ---: |",
    ]
    for key, row in report["by_class"].items():
        lines.append(
            f"| {key} | {row['cases']} | {row['committed']} | {row['correct']} |"
        )
    lines += ["", f"Choices by label: {report['choices']}."]
    if report["false_matches"]:
        lines += ["", "Wrong candidate choices before thresholding:", ""]
        lines += [
            f"- `{item['pair_id']}` ({item['label']}, canary {item['canary']}): "
            f"p = {item['probability']}"
            for item in report["false_matches"]
        ]
    return "\n".join(lines) + "\n"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2%}"
