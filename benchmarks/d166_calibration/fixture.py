"""The candidate fixture: JSONL I/O, the stratified sample, labels and the estimate."""

from collections import Counter
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from decimal import Decimal
import gzip
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION

LABELS = ("same", "different", "ambiguous")

TYPESAFE_USD_PER_INPUT_TOKEN = Decimal("0.000000042")
"""TypeSafe's local price, as ``adapters/typesafe.py`` meters it; output is free."""

BYTES_PER_TOKEN = 3
"""Typical bytes per token of JSON English text, for the expected spend only."""

RESERVED_OVERHEAD_TOKENS = 512
"""Billable tokens a provider may add to the request's own, reserved per call."""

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


# --- sample -------------------------------------------------------------------


def sample(
    *,
    extracted: list[dict[str, Any]],
    synthetic: list[dict[str, Any]],
    main_real: int,
    guarded_real: int,
) -> list[dict[str, Any]]:
    """The unlabelled candidate set: stratified real pairs plus every synthetic.

    Real pairs are stratified by nomination source and similarity band and
    drawn round-robin across strata (each stratum in SHA-256 order of its pair
    ids) up to ``main_real`` main and ``guarded_real`` guarded pairs, so small
    strata are kept whole and large ones are capped evenly.
    """
    chosen = [
        *_round_robin(
            records=[r for r in extracted if r["stratum"] == "main"], limit=main_real
        ),
        *_round_robin(
            records=[r for r in extracted if r["stratum"] == "guarded"],
            limit=guarded_real,
        ),
        *synthetic,
    ]
    return [{**record, "label": None, "labels": []} for record in chosen]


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
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fold two labellers' JSONL and the adjudicator's into the fixture.

    Each labeller line is ``{pair_id, labeller, label, rationale}`` with
    ``label`` one of same, different or ambiguous. The two files must not
    share a labeller id, and the adjudicator of a disputed pair must not be
    one of its labellers. A synthetic pair takes its
    label by construction. A real pair takes the label both labellers gave;
    after a disagreement it takes the adjudicator's, and stays unlabelled
    (``None``) until there is one. ``ambiguous`` is recorded and excluded from
    the measurement. Every labeller line is kept on the pair with its id and
    rationale.
    """
    if len(labellers) != 2:
        raise ValueError("merge-labels needs exactly two independent labellers")
    first, second = (_by_pair(rows) for rows in labellers)
    adjudicated = _by_pair(adjudication)
    shared = {str(row["labeller"]) for row in first.values()} & {
        str(row["labeller"]) for row in second.values()
    }
    if shared:
        raise ValueError(f"both vote files carry labeller id(s) {sorted(shared)}")
    merged: list[dict[str, Any]] = []
    stats: Counter[str] = Counter()
    for record in fixture:
        pair_id = record["pair_id"]
        if record["source"]["kind"] == "synthetic":
            labels = [
                {
                    "labeller": "construction",
                    "label": record["expected"],
                    "rationale": f"synthetic {record['source']['class']}",
                }
            ]
            merged.append({**record, "label": record["expected"], "labels": labels})
            continue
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
        merged.append(
            {
                **record,
                "label": label,
                "labels": [
                    {key: vote[key] for key in ("labeller", "label", "rationale")}
                    for vote in votes
                ],
            }
        )
    both = stats["both_labelled"]
    report = {
        "real_pairs_labelled_by_both": both,
        "agreed": stats["agreed"],
        "agreement": stats["agreed"] / both if both else None,
        "disagreed": stats["disagreed"],
        "adjudicated": stats["adjudicated"],
        "awaiting_adjudication": stats["disagreed"] - stats["adjudicated"],
        "labels": dict(
            sorted(Counter(f"{r['stratum']}|{r['label']}" for r in merged).items())
        ),
    }
    return merged, report


def _by_pair(rows: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows:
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


def states_digest(*, records: Sequence[Mapping[str, Any]]) -> str:
    """SHA-256 of every pair id and its states, in order: what Jev is asked.

    Labels are not part of it, so re-folding labels keeps an answers ledger
    valid, while any change to a state invalidates it.
    """
    digest = hashlib.sha256()
    for record in sorted(records, key=lambda r: r["pair_id"]):
        line = json.dumps([record["pair_id"], record["states"]], ensure_ascii=False)
        digest.update(line.encode("utf-8") + b"\n")
    return digest.hexdigest()


def estimate(*, records: Sequence[Mapping[str, Any]], model: str) -> dict[str, Any]:
    """Jev calls and spend for asking every pair in both orders; no calls.

    ``expected`` uses bytes / 3 tokens; ``reserved`` is the run's own
    per-call upper bound (bytes + ``RESERVED_OVERHEAD_TOKENS``, a token being
    at least one byte), which is what the budget must cover.
    """
    sizes = [
        len(request_bytes(model=model, state=record["states"][order]))
        for record in records
        for order in ORDERS
    ]
    expected = sum(math.ceil(size / BYTES_PER_TOKEN) for size in sizes)
    reserved = sum(size + RESERVED_OVERHEAD_TOKENS for size in sizes)
    return {
        "pairs": len(records),
        "calls": len(sizes),
        "remeasure_calls": 0,
        "model": model,
        "expected_input_tokens": expected,
        "reserved_input_tokens": reserved,
        "expected_usd": f"{expected * TYPESAFE_USD_PER_INPUT_TOKEN:.4f}",
        "reserved_usd": f"{reserved * TYPESAFE_USD_PER_INPUT_TOKEN:.4f}",
        "notes": [
            "Both orders are asked for every pair, so the ask_both_orders"
            " re-measure combines answers already collected: no extra calls.",
            "TypeSafe direct route: $0.042 per million input tokens, output free"
            " (priced locally in adapters/typesafe.py). Expected tokens are request"
            " bytes / 3. Before each call the run reserves request bytes + 512"
            " tokens, a verified upper bound because a token is at least one byte.",
            "The OpenRouter route is not supported for the paid run: its charge is"
            " known only from the response, so a budget cannot be enforced"
            " before a call.",
        ],
    }
