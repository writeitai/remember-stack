"""The candidate fixture: JSONL I/O, the stratified sample, labels and the estimate."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from decimal import Decimal
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any
from typing import TYPE_CHECKING

from benchmarks.d166_calibration.synthesize import real_splits
from benchmarks.locomo.dataset import DATASET_COMMIT
from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION

if TYPE_CHECKING:
    from benchmarks.d166_calibration.run import Route

LABELS = ("same", "different", "ambiguous")

TYPESAFE_USD_PER_INPUT_TOKEN = Decimal("0.000000042")
"""TypeSafe's local price, as ``adapters/typesafe.py`` meters it; output is free."""

BYTES_PER_TOKEN = 3
"""Typical bytes per token of JSON English text, for the expected spend only."""

OVERHEAD_TOKENS = 512
"""Billable tokens a provider may add to a request's own, in the spend bound."""

ATTEMPTS_PER_CALL = 4
"""HTTP attempts per ``TypeSafeSystemOneClient.evaluate``: one plus three retries."""

ORDERS = ("ab", "ba")


def read_jsonl(*, path: Path) -> list[dict[str, Any]]:
    """Every record of a JSONL file, in file order (gzip when it ends in .gz)."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl(*, path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    """Write records one per line, keys in insertion order.

    Keys are never sorted: a rendered state must keep the engine renderer's
    field order, because that order is part of the request Jev receives.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(
        json.dumps(record, ensure_ascii=False) + "\n" for record in records
    ).encode("utf-8")
    if path.suffix == ".gz":
        data = gzip.compress(data, mtime=0)
    path.write_bytes(data)


def duplicate_pair_ids(*, records: Iterable[Mapping[str, Any]]) -> list[str]:
    """Pair ids that occur more than once: each would count as extra evidence."""
    counts = Counter(str(record["pair_id"]) for record in records)
    return sorted(pair_id for pair_id, count in counts.items() if count > 1)


def _require_unique(records: Iterable[Mapping[str, Any]]) -> None:
    duplicates = duplicate_pair_ids(records=records)
    if duplicates:
        raise ValueError(f"duplicate pair ids, first {duplicates[0]}")


# --- sample -------------------------------------------------------------------


def sample(
    *,
    extracted: list[dict[str, Any]],
    synthetic: list[dict[str, Any]],
    main_real: int,
    guarded_real: int,
) -> list[dict[str, Any]]:
    """The unlabelled candidate set: real pairs, real splits and every synthetic.

    Real pairs are stratified by nomination source and similarity band and
    drawn round-robin across strata (each stratum in SHA-256 order of its pair
    ids) up to ``main_real`` main and ``guarded_real`` guarded pairs, so small
    strata are kept whole and large ones are capped evenly. The real splits
    (``synthesize.real_splits``) are built from the same extracted pairs. A
    pair id given twice (a store extracted twice, say) is refused.
    """
    _require_unique([*extracted, *synthetic])
    splits = real_splits(extracted=extracted)
    _require_unique([*extracted, *splits, *synthetic])
    chosen = [
        *_round_robin(
            records=[r for r in extracted if r["stratum"] == "main"], limit=main_real
        ),
        *_round_robin(
            records=[r for r in extracted if r["stratum"] == "guarded"],
            limit=guarded_real,
        ),
        *splits,
        *synthetic,
    ]
    return [{**record, "label": None, "labels": []} for record in chosen]


_SESSION = re.compile(r"session\s+D?(\d+)\s*$")


def blind(record: Mapping[str, Any]) -> dict[str, Any]:
    """A labelling packet's view of a pair: every source title in one neutral form.

    For labellers only. The fixture keeps the engine's exact render, real
    titles included, because that is what Jev is asked on. A labeller is
    shown the blinded states instead, so a title cannot tell it which pairs
    are real: each title becomes ``Conversation <n> — session <k>``, where
    ``n`` is derived from the pair id and ``k`` is the title's own session
    number. The original titles are listed in ``source.titles`` so the packet
    builder can fetch the excerpts. Nothing else in the state changes.
    """
    number = int(_digest(str(record["pair_id"]))[:8], 16) % 90 + 10
    originals: set[str] = set()

    def neutral(title: str) -> str:
        match = _SESSION.search(title)
        if match is None:
            raise ValueError(f"{record['pair_id']}: no session in title {title!r}")
        originals.add(title)
        return f"Conversation {number} — session {match.group(1)}"

    state = record["states"]["ab"]

    def neutral_source(source: Mapping[str, Any]) -> dict[str, Any]:
        for field in ("title", "document"):
            if source.get(field):
                return {**source, field: neutral(source[field])}
        return dict(source)

    blinded = {
        **state,
        **{
            side: {
                **state[side],
                "sources": [
                    neutral_source(source) for source in state[side]["sources"]
                ],
            }
            for side in ("entity_a", "entity_b")
        },
    }
    return {
        **record,
        "source": {**record["source"], "titles": sorted(originals)},
        "states": {"ab": blinded, "ba": _swap_state(blinded)},
    }


def stratum_key(record: Mapping[str, Any]) -> str:
    """Nomination source and similarity band, e.g. ``spelling+vector|spelling:0.70-0.90``."""
    source = "+".join(record["nominated_by"]) or record["source"]["kind"]
    return f"{source}|{record['similarity_band']}"


def _round_robin(*, records: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    strata: dict[str, list[dict[str, Any]]] = {}
    for record in sorted(records, key=lambda r: _digest(r["pair_id"])):
        strata.setdefault(stratum_key(record), []).append(record)
    queues = [strata[key] for key in sorted(strata)]
    chosen: list[dict[str, Any]] = []
    depth = 0
    while len(chosen) < limit and any(depth < len(queue) for queue in queues):
        for queue in queues:
            if depth < len(queue) and len(chosen) < limit:
                chosen.append(queue[depth])
        depth += 1
    return sorted(chosen, key=lambda r: r["pair_id"])


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sample_report(*, records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts per stratum, source and expected label; real guarded supply."""
    real_guarded = sum(
        r["stratum"] == "guarded" and r["source"]["kind"] == "store" for r in records
    )
    return {
        "pairs": len(records),
        "by_stratum": dict(Counter(r["stratum"] for r in records)),
        "by_source": dict(
            Counter(f"{r['stratum']}|{r['source']['kind']}" for r in records)
        ),
        "synthetic_expected": dict(
            Counter(
                f"{r['stratum']}|{r['expected']}"
                for r in records
                if r["source"]["kind"] == "synthetic"
            )
        ),
        "real_splits": sum(r["source"]["kind"] == "real_split" for r in records),
        "real_strata": dict(
            sorted(
                Counter(
                    f"{r['stratum']}|{stratum_key(r)}"
                    for r in records
                    if r["source"]["kind"] == "store"
                ).items()
            )
        ),
        "real_guarded_pairs": real_guarded,
        "real_guarded_sufficient": real_guarded >= 50,
    }


# --- labels ---------------------------------------------------------------------


def merge_labels(
    *,
    fixture: list[dict[str, Any]],
    labellers: Sequence[Sequence[Mapping[str, Any]]],
    adjudication: Sequence[Mapping[str, Any]],
    cross_check: Sequence[Mapping[str, Any]],
    allowed_states: Callable[..., set[str]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fold the labellers', adjudicator's and cross-family labeller's JSONL in.

    ``allowed_states(record=...)`` gives the labelling-state hashes a vote on
    a record may carry; it defaults to the identity pairs' plain or blinded
    state (``labelling_states``), and the D167 recognition fixture passes its
    own.

    Each labeller line is ``{pair_id, labeller, label, rationale}`` with
    ``label`` one of same, different or ambiguous, and ``state_sha256``, the
    labelling state the voter was shown (``labelling_state_sha256``): either
    the fixture's state or its blinded form. A vote on edited evidence is refused. D174 can preserve votes through the
    exact historical view of an upgraded LoCoMo record. The two files must not
    share a labeller id, and the adjudicator of a disputed pair must not be
    one of its labellers. A synthetic pair takes its
    label by construction. A real pair takes the label both labellers gave;
    after a disagreement it takes the adjudicator's, and stays unlabelled
    (``None``) until there is one. ``ambiguous`` is recorded and excluded from
    the measurement. Every labeller line is kept on the pair with its id and
    rationale.

    The final label of a real pair is the Claude consensus (agreement or
    adjudication) only where the cross-family labeller (``cross_check``, a
    model of another family) gives the same answer; where it answers
    otherwise the pair is ``excluded``, and until it has answered the pair
    stays unlabelled.
    """
    if len(labellers) != 2:
        raise ValueError("merge-labels needs exactly two independent labellers")
    _require_unique(fixture)
    first, second = (_by_pair(rows) for rows in labellers)
    adjudicated = _by_pair(adjudication)
    shared = {str(row["labeller"]) for row in first.values()} & {
        str(row["labeller"]) for row in second.values()
    }
    if shared:
        raise ValueError(f"both vote files carry labeller id(s) {sorted(shared)}")
    crossed = _by_pair(cross_check)
    reused = {str(row["labeller"]) for row in crossed.values()} & (
        {str(row["labeller"]) for row in first.values()}
        | {str(row["labeller"]) for row in second.values()}
        | {str(row["labeller"]) for row in adjudicated.values()}
    )
    if reused:
        raise ValueError(f"the cross-family labeller reuses id(s) {sorted(reused)}")
    merged: list[dict[str, Any]] = []
    stats: Counter[str] = Counter()
    stale: list[str] = []
    for record in fixture:
        pair_id = record["pair_id"]
        if record["source"]["kind"] != "store":
            labels = [
                {
                    "labeller": "construction",
                    "label": record["expected"],
                    "rationale": f"{record['source']['kind']} {record['source']['class']}",
                }
            ]
            merged.append({**record, "label": record["expected"], "labels": labels})
            continue
        allowed = (allowed_states or labelling_states)(record=record)
        for rows in (first, second, adjudicated, crossed):
            vote = rows.get(pair_id)
            if vote is not None and vote.get("state_sha256") not in allowed:
                stale.append(f"{pair_id} ({vote['labeller']})")
        votes = [rows[pair_id] for rows in (first, second) if pair_id in rows]
        label: str | None = None
        if len(votes) == 2:
            stats["both_labelled"] += 1
            if votes[0]["label"] == votes[1]["label"]:
                stats["agreed"] += 1
                label = str(votes[0]["label"])
            else:
                stats["disagreed"] += 1
                if pair_id in adjudicated:
                    adjudicator = adjudicated[pair_id]["labeller"]
                    if adjudicator in {vote["labeller"] for vote in votes}:
                        raise ValueError(
                            f"{pair_id}: the adjudicator {adjudicator!r} also "
                            "labelled this pair"
                        )
                    stats["adjudicated"] += 1
                    votes.append(adjudicated[pair_id])
                    label = str(adjudicated[pair_id]["label"])
        if label is not None:
            if pair_id not in crossed:
                stats["awaiting_cross_check"] += 1
                label = None
            else:
                votes.append(crossed[pair_id])
                if crossed[pair_id]["label"] == label:
                    stats["cross_agreed"] += 1
                else:
                    stats["excluded"] += 1
                    label = "excluded"
        merged.append(
            {
                **record,
                "label": label,
                "labels": [
                    {
                        key: vote[key]
                        for key in ("labeller", "label", "rationale", "state_sha256")
                    }
                    for vote in votes
                ],
            }
        )
    if stale:
        raise ValueError(
            f"{len(stale)} vote(s) were given another state than the fixture's, "
            f"first {stale[0]}: label those pairs again"
        )
    both = stats["both_labelled"]
    report = {
        "real_pairs_labelled_by_both": both,
        "agreed": stats["agreed"],
        "agreement": stats["agreed"] / both if both else None,
        "disagreed": stats["disagreed"],
        "adjudicated": stats["adjudicated"],
        "awaiting_adjudication": stats["disagreed"] - stats["adjudicated"],
        "cross_agreed": stats["cross_agreed"],
        "excluded_by_cross_check": stats["excluded"],
        "awaiting_cross_check": stats["awaiting_cross_check"],
        "labels": dict(
            sorted(
                Counter(
                    f"{r.get('stratum') or r['source']['class']}|{r['label']}"
                    for r in merged
                ).items()
            )
        ),
    }
    return merged, report


def remerge_embedded_labels(
    *,
    fixture: Sequence[Mapping[str, Any]],
    allowed_states: Callable[..., set[str]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Reapply saved votes in the same order as merge_labels recorded them."""
    files: tuple[list[dict[str, Any]], ...] = ([], [], [], [])
    for record in fixture:
        if record["source"]["kind"] != "store":
            continue
        votes = record.get("labels") or ()
        roles = [0, 1]
        if len(votes) > 2:
            roles += [2, 3] if votes[0]["label"] != votes[1]["label"] else [3]
        if len(votes) > len(roles):
            raise ValueError(
                f"{record['pair_id']} embeds more votes than merge-labels keeps"
            )
        for role, vote in zip(roles, votes, strict=False):
            files[role].append({"pair_id": record["pair_id"], **vote})
    return merge_labels(
        fixture=[
            {key: value for key, value in record.items() if key != "labels"}
            for record in fixture
        ],
        labellers=files[:2],
        adjudication=files[2],
        cross_check=files[3],
        allowed_states=allowed_states,
    )


def labelling_state_sha256(state: Mapping[str, Any]) -> str:
    """SHA-256 of the content of a state a labeller was shown (key order aside)."""
    return hashlib.sha256(
        json.dumps(state, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def locomo_source(*, historical: Mapping[str, Any], store: str) -> dict[str, str]:
    """Recover a pinned LoCoMo document's provenance from its original title."""
    title = historical["document"]
    match = re.fullmatch(rf"LoCoMo {re.escape(store)} — session (D[1-9][0-9]*)", title)
    if match is None:
        raise ValueError(f"{store}: invalid historical LoCoMo title {title!r}")
    return {
        "claim": historical["claim"],
        "source_kind": "locomo",
        "title": title,
        "location": f"{DATASET_COMMIT}/{store}/{match[1]}",
        "date": historical["date"],
    }


def historical_locomo_source(
    *, source: Mapping[str, Any], store: str
) -> dict[str, Any]:
    """Project a canonical LoCoMo source to exactly what historical voters saw."""
    if set(source) == {"claim", "document", "date"}:
        return dict(source)
    historical = {
        "claim": source.get("claim"),
        "document": source.get("title"),
        "date": source.get("date"),
    }
    if not isinstance(historical["document"], str) or source != locomo_source(
        historical=historical, store=store
    ):
        raise ValueError(f"{store}: source does not match historical LoCoMo provenance")
    return historical


def labelling_states(*, record: Mapping[str, Any]) -> set[str]:
    """The pair's current plain and blinded views, plus its exact D166 view."""
    state = record["states"]["ab"]
    allowed = {
        labelling_state_sha256(state),
        labelling_state_sha256(blind(record)["states"]["ab"]),
    }
    if record["source"]["kind"] != "store":
        return allowed
    try:
        historical = {
            **state,
            **{
                side: {
                    **state[side],
                    "sources": [
                        historical_locomo_source(
                            source=source, store=record["source"]["store"]
                        )
                        for source in state[side]["sources"]
                    ],
                }
                for side in ("entity_a", "entity_b")
            },
        }
    except ValueError:
        return allowed
    allowed.add(labelling_state_sha256(historical))
    allowed.add(
        labelling_state_sha256(
            blind({**record, "states": {"ab": historical}})["states"]["ab"]
        )
    )
    return allowed


VOTE_FIELDS = ("pair_id", "labeller", "label", "rationale", "state_sha256")


def export_votes(
    *, records: Iterable[Mapping[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Every vote the fixture embeds, grouped by labeller id, as vote files.

    The checked-in fixture holds each real pair's votes (``labels``); these
    are the files ``merge-labels`` folds back in after a rebuild. Votes by
    construction are not exported: ``merge-labels`` derives them.
    """
    files: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        for vote in record.get("labels", ()):
            if vote["labeller"] == "construction":
                continue
            files.setdefault(str(vote["labeller"]), []).append(
                {
                    "pair_id": record["pair_id"],
                    **{key: vote[key] for key in VOTE_FIELDS[1:]},
                }
            )
    return files


def _by_pair(rows: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        missing = [key for key in VOTE_FIELDS if not isinstance(row.get(key), str)]
        if missing:
            raise ValueError(f"{row.get('pair_id')}: a vote needs {missing}")
        if row.get("label") not in LABELS:
            raise ValueError(f"{row.get('pair_id')}: label must be one of {LABELS}")
        if row["pair_id"] in found:
            raise ValueError(f"{row['pair_id']}: labelled twice by one labeller")
        found[str(row["pair_id"])] = row
    return found


# --- requests and estimate ------------------------------------------------------


def request_bytes(*, model: str, state: Mapping[str, Any]) -> bytes:
    """The JSON body ``TypeSafeSystemOneClient`` posts for one identity call.

    The same payload and encoding httpx uses for ``json=``: compact separators,
    UTF-8, and the state's own key order.
    """
    return json.dumps(
        {"model": model, "state": dict(state), "questions": identity_question()},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def outdated_rows(*, records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Pair ids whose state was rendered for another question or renderer."""
    return [
        str(record["pair_id"])
        for record in records
        if record.get("question_version") != IDENTITY_PAIR_QUESTION_VERSION
        or record.get("renderer") != IDENTITY_STATE_RENDERER_VERSION
    ]


def misordered_pairs(*, records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Pair ids whose ``ba`` state is not the engine's swap of ``ab``.

    Otherwise a copied ``ab`` would be asked twice and the order-swap measure
    would see no reversal.
    """
    return [
        str(record["pair_id"])
        for record in records
        if json.dumps(record["states"]["ba"])
        != json.dumps(_swap_state(record["states"]["ab"]))
    ]


def estimate(
    *, records: Sequence[Mapping[str, Any]], model: str, route: Route = "typesafe"
) -> dict[str, Any]:
    """Jev calls and spend for asking every pair in both orders."""
    sizes = [
        len(request_bytes(model=model, state=record["states"][order]))
        for record in records
        for order in ORDERS
    ]
    spend = estimate_spend(sizes=sizes, route=route)
    return {
        "pairs": len(records),
        "calls": len(sizes),
        "remeasure_calls": 0,
        "model": model,
        **spend,
        "notes": [
            "Both orders are asked for every pair. The ask_both_orders"
            " re-measure uses the answers already collected.",
            *spend["notes"],
        ],
    }


def estimate_spend(*, sizes: Sequence[int], route: Route) -> dict[str, Any]:
    """Price the request sizes using TypeSafe's local input-token rate."""
    expected = sum(math.ceil(size / BYTES_PER_TOKEN) for size in sizes)
    largest = max(sizes, default=0)
    report = {
        "route": route,
        "expected_input_tokens": expected,
        "largest_request_bytes": largest,
    }
    expected_usd = f"{expected * TYPESAFE_USD_PER_INPUT_TOKEN:.4f}"
    if route == "openrouter":
        return {
            **report,
            "typesafe_equivalent_usd": expected_usd,
            "notes": [
                "TypeSafe direct pricing is shown as a reference estimate."
                " OpenRouter charges are recorded from usage.cost."
            ],
        }
    per_attempt = (largest + OVERHEAD_TOKENS) * TYPESAFE_USD_PER_INPUT_TOKEN
    return {
        **report,
        "expected_usd": expected_usd,
        "bound_usd_per_attempt": f"{per_attempt:.6f}",
        "bound_usd_at_max_calls": f"{len(sizes) * ATTEMPTS_PER_CALL * per_attempt:.4f}",
        "notes": [
            "TypeSafe direct route: $0.042 per million input tokens, output free"
            " (priced locally in adapters/typesafe.py). Expected tokens are request"
            " bytes / 3.",
            "Bound: --max-calls x 4 HTTP attempts (the adapter retries up to three"
            " times) x (largest request bytes + 512) tokens x the input price.",
        ],
    }
