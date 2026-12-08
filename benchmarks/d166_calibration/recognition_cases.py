"""D167 recognition calibration cases: real ones from the D166 fixture, and synthetic.

A case is one incoming mention (a name and the claim it occurs in) and the
candidate snapshot blocking would give it: candidate entities with names,
aliases, salient facts and the profile built from them, in blocking order.
It is stored in the labelled-fixture format of D166 slice 5 (``pair_id``,
``source``, ``expected``, ``label``, ``labels``), so the same vote files and
``merge-labels`` apply.

Real cases reuse the real LoCoMo entity records already in the D166 fixture
(``candidates.jsonl.gz``), so no store is restored:

- ``real_root`` (expected ``same``): the latest source claim naming a real
  root as the mention, and the root's facts sourced from earlier documents as
  the one candidate;
- ``real_pair`` (expected ``different``): the latest source claim naming one
  record of a nominated real pair that D166 labelled ``different``, against
  the other record's facts sourced from earlier documents as the one
  candidate.

A candidate is named only by what its earlier sources call it.

Their labels come from the labelling procedure (two Claude labellers, an
adjudicator for disagreements, and GPT-6.2 sol as cross-check), because a
store's records were built by match-biased recognition and one root's claims
need not all name one referent. Synthetic cases (invented names) are labelled
by construction.

Blocking is production's: a candidate is shown when one of its names has the
mention's lemma (T0), and only then are exact candidates shown; otherwise
every candidate must reach the mention by trigram similarity at the
resolver's ``trigram_floor`` (T1). Phonetic-only (T2) reachability is not
used here, so a Python trigram check decides; a PostgreSQL test confirms each
case with the resolver's own reachability statement.
"""

from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
import hashlib
import json
from random import Random
import re
from typing import Any

from benchmarks.d166_calibration.provenance_cases import CASES as PROVENANCE_CASES
from benchmarks.d166_calibration.synthesize import _CITIES
from benchmarks.d166_calibration.synthesize import _FIRST
from benchmarks.d166_calibration.synthesize import _HOBBIES
from benchmarks.d166_calibration.synthesize import _JOBS
from benchmarks.d166_calibration.synthesize import _PET_NAMES
from benchmarks.d166_calibration.synthesize import _PETS
from benchmarks.d166_calibration.synthesize import _RELATIONS
from benchmarks.d166_calibration.synthesize import _SPEAKERS
from benchmarks.d166_calibration.synthesize import _SURNAME
from rememberstack.core.source_provenance import Provenance
from rememberstack.eval.resolution import numbered_variants
from rememberstack.model import ResolverConfig
from rememberstack.spine.entity_eligibility import surface_appears_in_claim
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.profile_refresher import PROFILE_SALIENT_FACT_LIMIT
from rememberstack.spine.profile_refresher import profile_summary
from rememberstack.spine.recognition_question import RECOGNITION_QUESTION_VERSION

TRIGRAM_FLOOR = float(ResolverConfig.model_fields["trigram_floor"].default)
BLOCKING_LIMIT = int(ResolverConfig.model_fields["blocking_limit"].default)

# --- blocking -------------------------------------------------------------------

_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def trigrams(value: str) -> set[str]:
    """pg_trgm's trigram set: each alphanumeric word lowercased and padded
    with two spaces before and one after."""
    found: set[str] = set()
    for word in _WORD.findall(value.lower()):
        padded = f"  {word} "
        found.update(padded[index : index + 3] for index in range(len(padded) - 2))
    return found


def similarity(left: str, right: str) -> float:
    """pg_trgm ``similarity``: shared trigrams over the union."""
    a, b = trigrams(left), trigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def blocking(
    *, mention: str, candidates: Sequence[Mapping[str, Any]]
) -> list[tuple[str, float]] | None:
    """Each candidate's blocking tier and score, in blocking order, or ``None``.

    ``None`` means production would not show exactly these candidates: some
    candidate is unreachable, or an exact (T0) candidate sits beside a loose
    one (the exact tier, when non-empty, is shown alone), or there are more
    than ``blocking_limit``. The order is the resolver's: T0 in the given
    order (first seen), T1 by best alias trigram score, descending.
    """
    if not candidates or len(candidates) > BLOCKING_LIMIT:
        return None
    lemma = normalized_lemma(surface=mention)
    exact = [
        any(
            normalized_lemma(surface=name) == lemma
            for name in (candidate["canonical_name"], *candidate["aliases"])
        )
        for candidate in candidates
    ]
    if all(exact):
        return [("T0", 1.0)] * len(candidates)
    if any(exact):
        return None
    scores = [
        max(
            similarity(normalized_lemma(surface=name), lemma)
            for name in (candidate["canonical_name"], *candidate["aliases"])
        )
        for candidate in candidates
    ]
    if min(scores) < TRIGRAM_FLOOR:
        return None
    return [("T1", score) for score in scores]


def _ordered(
    *, mention: str, candidates: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """The candidates with their tiers, in blocking order; ``None`` if unreachable."""
    tiers = blocking(mention=mention, candidates=candidates)
    if tiers is None:
        return None
    tagged = [
        {**candidate, "blocking_tier": tier, "trigram_score": round(score, 4)}
        for candidate, (tier, score) in zip(candidates, tiers, strict=True)
    ]
    return sorted(tagged, key=lambda item: -item["trigram_score"])


def candidate(
    *,
    key: str,
    name: str,
    aliases: Sequence[str],
    facts: Sequence[str],
    sources: Sequence[Provenance] = (),
) -> dict[str, Any]:
    """One candidate as the resolver loads it: salient facts and their profile."""
    kept = tuple(facts[:PROFILE_SALIENT_FACT_LIMIT])
    return {
        "key": key,
        "canonical_name": name,
        "aliases": list(dict.fromkeys(aliases)),
        "facts": list(kept),
        "profile": profile_summary(salient_facts=kept) if kept else None,
        **({"sources": list(sources)} if sources else {}),
    }


def is_canary(*, mention: str, candidates: Sequence[Mapping[str, Any]]) -> bool:
    """A hard canary (identity design §8): a same-lemma (T0) snapshot, or a
    candidate whose name differs from the mention only in its numbers.

    Any committed match on a canary that misses the labelled candidate is a
    canary false match (§3.4). Decided from the names, never from a class.
    """
    tiers = blocking(mention=mention, candidates=candidates)
    if tiers is not None and tiers[0][0] == "T0":
        return True
    return any(
        numbered_variants(surface_a=name, surface_b=mention)
        for item in candidates
        for name in (item["canonical_name"], *item["aliases"])
    )


def case(
    *,
    pair_id: str,
    source: dict[str, Any],
    expected: str,
    mention: str,
    claim: str,
    candidates: list[dict[str, Any]],
    correct: str | None,
    context: dict[str, Any] | None = None,
    mention_source: Provenance | None = None,
) -> dict[str, Any] | None:
    """One fixture record, or ``None`` when blocking would not show it so."""
    if not surface_appears_in_claim(surface=mention, claim_text=claim):
        raise ValueError(f"{pair_id}: mention {mention!r} is not in its claim")
    ordered = _ordered(mention=mention, candidates=candidates)
    if ordered is None:
        return None
    return {
        "pair_id": pair_id,
        "source": source,
        "expected": expected,
        "correct": correct,
        "canary": is_canary(mention=mention, candidates=ordered),
        # more than one candidate Jev may choose (evidence-bearing, §3.2)
        "multi": sum(
            bool((c["profile"] or "").strip()) or any(f.strip() for f in c["facts"])
            for c in ordered
        )
        > 1,
        "mention": {"name": mention, "claim": claim},
        **({"mention_source": mention_source} if mention_source else {}),
        "candidates": ordered,
        "context": context,
        "question_version": RECOGNITION_QUESTION_VERSION,
        "t3": None,
        "label": None,
        "labels": [],
    }


# --- real cases from the D166 fixture -------------------------------------------

SOURCED_FACTS = 3
"""D166 renders one source per fact, in fact order, for the first
``sources_per_entity`` (3) facts; later facts carry no source."""


def _document_key(source: Mapping[str, Any]) -> str | None:
    return source.get("location") or source.get("title") or source.get("document")


def _provenance(source: Mapping[str, Any]) -> Provenance:
    fields = {
        key: source[key]
        for key in ("source_kind", "title", "location", "tags", "authors", "date")
        if source.get(key)
    }
    if "title" not in fields and source.get("document"):
        fields["title"] = source["document"]
    return fields


def _evidence(
    *, record: Mapping[str, Any], claim_source: Mapping[str, Any]
) -> tuple[list[str], list[Mapping[str, Any]]] | None:
    """The record's facts sourced from documents dated before the claim's.

    In production a candidate holds only facts from documents ingested before
    the mention's: a fact from the claim's own document (a different claim of
    the same page included) or from a later one would let the case show
    evidence production could not have. Each LoCoMo session is one document
    with its own date, so an earlier date is an earlier, separate document.
    Only facts with a known source are kept; ``None`` when the record's facts
    and sources do not line up as D166 renders them.
    """
    facts, sources = list(record["facts"]), list(record["sources"])
    if len(sources) != min(len(facts), SOURCED_FACTS):
        return None
    kept = [
        (fact, source)
        for fact, source in zip(facts, sources, strict=False)
        if (document := _document_key(source)) is not None
        and document != _document_key(claim_source)
        and source.get("date")
        and source["date"] < claim_source["date"]
    ]
    return [fact for fact, _ in kept], [source for _, source in kept]


def _dated_names(
    *, record: Mapping[str, Any], sources: Sequence[Mapping[str, Any]]
) -> list[str]:
    """The record's names that its earlier sources themselves use, in order.

    The completed store's names include ones first seen in the mention's own
    document or a later one; a candidate in production holds only names its
    earlier documents gave it. A name counts when one of the kept source
    claims (``_evidence``) uses it; the first is the candidate's name.
    """
    return [
        name
        for name in record["names"]
        if any(
            surface_appears_in_claim(surface=name, claim_text=source["claim"])
            for source in sources
        )
    ]


def _mention_from(*, record: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]] | None:
    """The record's latest source claim naming it, and the name it uses.

    The latest claim arrives after the most of the record's other evidence,
    as a mention of a known referent does in production (``_evidence``).
    """
    sources = sorted(
        (
            source
            for source in record["sources"]
            if source.get("date") and _document_key(source)
        ),
        key=lambda source: source["date"],
    )
    for source in reversed(sources):
        names = sorted(
            (
                name
                for name in record["names"]
                if surface_appears_in_claim(surface=name, claim_text=source["claim"])
            ),
            key=len,
            reverse=True,
        )
        if names:
            return names[0], source
    return None


def _opaque(derived: str, *, store: str) -> str:
    """A real case's id: it must not tell a labeller how the case was built."""
    return f"real:{store}:{hashlib.sha256(derived.encode('utf-8')).hexdigest()[:16]}"


def real_cases(*, d166: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Recognition cases built from the D166 fixture's real records.

    ``real_root``: every distinct real root (a record of a real nominated
    pair) with a source claim naming it gives one case, its latest such claim
    against the root's facts sourced from earlier documents. ``real_pair``:
    every real pair D166 labelled ``different`` gives one case, the latest
    claim naming one record (the side chosen deterministically) against the
    other record's facts sourced from earlier documents. A candidate keeps
    only facts whose known source is a document dated before the claim's
    (``_evidence``), and only the names those earlier sources use
    (``_dated_names``). Cases with no such fact or name, or that blocking
    would not show, are dropped.
    """
    records: list[dict[str, Any]] = []
    roots: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for row in d166:
        if row["source"]["kind"] != "store":
            continue
        store, low, high = str(row["pair_id"]).split(":")
        state = row["states"]["ab"]
        roots.setdefault(f"{store}:{low}", (store, state["entity_a"]))
        roots.setdefault(f"{store}:{high}", (store, state["entity_b"]))
        if row["label"] != "different":
            continue
        rng = Random(f"d167-calibration:real_pair:{row['pair_id']}")
        sides = [(low, state["entity_a"], state["entity_b"])]
        sides.append((high, state["entity_b"], state["entity_a"]))
        rng.shuffle(sides)
        for root_id, mentioned, other in sides:
            found = _mention_from(record=mentioned)
            if found is None:
                continue
            name, source = found
            evidence = _evidence(record=other, claim_source=source)
            if evidence is None or not evidence[0]:
                continue
            names = _dated_names(record=other, sources=evidence[1])
            if not names:
                continue
            other_id = high if root_id == low else low
            derived = f"real_pair:{store}:{root_id}:{other_id}"
            built = case(
                pair_id=_opaque(derived, store=store),
                source={
                    "kind": "store",
                    "class": "real_pair",
                    "store": store,
                    "derived_from": derived,
                },
                expected="different",
                mention=name,
                claim=source["claim"],
                mention_source=_provenance(source),
                candidates=[
                    candidate(
                        key="candidate",
                        name=names[0],
                        aliases=names,
                        facts=evidence[0],
                        sources=[_provenance(item) for item in evidence[1]],
                    )
                ],
                correct=None,
                context={
                    "claim_source": source,
                    "candidate_sources": {"candidate": evidence[1]},
                },
            )
            if built is not None:
                records.append(built)
                break
    for root_key, (store, root) in sorted(roots.items()):
        found = _mention_from(record=root)
        if found is None:
            continue
        name, source = found
        evidence = _evidence(record=root, claim_source=source)
        if evidence is None or not evidence[0]:
            continue
        names = _dated_names(record=root, sources=evidence[1])
        if not names:
            continue
        derived = f"real_root:{root_key}"
        built = case(
            pair_id=_opaque(derived, store=store),
            source={
                "kind": "store",
                "class": "real_root",
                "store": store,
                "derived_from": derived,
            },
            expected="same",
            mention=name,
            claim=source["claim"],
            mention_source=_provenance(source),
            candidates=[
                candidate(
                    key="candidate",
                    name=names[0],
                    aliases=names,
                    facts=evidence[0],
                    sources=[_provenance(item) for item in evidence[1]],
                )
            ],
            correct="candidate",
            context={
                "claim_source": source,
                "candidate_sources": {"candidate": evidence[1]},
            },
        )
        if built is not None:
            records.append(built)
    return sorted(records, key=lambda record: record["pair_id"])


# --- synthetic people --------------------------------------------------------------

_EVENTS = (
    "started a pottery class", "adopted a rescue cat", "ran a first half marathon",
    "repainted the kitchen", "booked a trip to Lisbon", "joined a choir",
    "bought a used camper van", "planted tomatoes on the balcony",
    "took a weekend course in first aid", "started learning Portuguese",
    "fixed an old bicycle", "hosted a board-game night",
    "signed up for a charity bake sale", "went to a jazz concert",
)  # fmt: skip
_MALE_FIRST = (
    "Jon", "Nate", "Evan", "Calvin", "Tomas", "Omar", "Felix", "Rafael",
    "Dante", "Leon", "Ivan", "Bruno", "Mateo", "Kofi",
)  # fmt: skip
_SITES = ("Brno", "Prague", "Ostrava", "Plzen", "Olomouc", "Liberec")
_ROLES = (
    "sales manager", "IT support technician", "payroll accountant",
    "warehouse supervisor", "product designer", "HR coordinator",
)  # fmt: skip
_COMPANIES = (
    "Granite Peak Logistics", "Bayview Analytics", "Cedar Hills Software",
    "Northbridge Freight", "Silver Pine Insurance", "Lakeside Robotics",
)  # fmt: skip


def _person(rng: Random, *, first: str, last: str) -> dict[str, str]:
    """One invented person's attributes."""
    return {
        "first": first,
        "last": last,
        "full": f"{first} {last}",
        "job": rng.choice(_JOBS),
        "city": rng.choice(_CITIES),
        "hobby": rng.choice(_HOBBIES),
        "pet": rng.choice(_PETS),
        "pet_name": rng.choice(_PET_NAMES),
        "relation": rng.choice(_RELATIONS),
        "speaker": rng.choice(_SPEAKERS),
        "born": str(rng.randint(1950, 2002)),
    }


def _namesake(rng: Random, person: Mapping[str, str]) -> dict[str, str]:
    """Another person with the same name whose every attribute differs."""
    other = _person(rng, first=person["first"], last=person["last"])
    other["speaker"] = person["speaker"]
    for key, pool in (
        ("job", _JOBS),
        ("city", _CITIES),
        ("hobby", _HOBBIES),
        ("pet", _PETS),
        ("pet_name", _PET_NAMES),
        ("relation", _RELATIONS),
    ):
        other[key] = rng.choice([value for value in pool if value != person[key]])
    other["born"] = str(
        rng.choice(
            [year for year in range(1950, 2003) if abs(year - int(person["born"])) >= 8]
        )
    )
    return other


_PET_NOUN = {
    "a beagle": "beagle", "two cats": "cat", "a parrot": "parrot",
    "a rescue greyhound": "greyhound", "a tortoise": "tortoise",
}  # fmt: skip

_DETAILS = ("job", "city", "relation", "pet")
"""The identifying attributes a claim may share with, or contradict, a profile."""


def _facts(person: Mapping[str, str], *, name: str) -> dict[str, str]:
    """Every fact sentence about a person, by attribute."""
    return {
        "job": f"{name} works as {person['job']}.",
        "city": f"{name} lives in {person['city']}.",
        "relation": f"{name} is {person['speaker']}'s {person['relation']}.",
        "pet": f"{name} has a pet {_PET_NOUN[person['pet']]} named {person['pet_name']}.",
        "hobby": f"{name} enjoys {person['hobby']}.",
        "born": f"{name} was born in {person['born']}.",
    }


def _profile_facts(
    rng: Random, person: Mapping[str, str], *, name: str, keep: str | None
) -> list[str]:
    """Two to six of a person's facts, always including ``keep`` when given."""
    pool = _facts(person, name=name)
    keys = list(pool)
    rng.shuffle(keys)
    count = rng.randint(2, 6)
    chosen = keys[:count]
    if keep is not None and keep not in chosen:
        chosen[0] = keep
    return [pool[key] for key in keys if key in chosen]


def _detail_phrase(person: Mapping[str, str], *, detail: str, mention: str) -> str:
    """A claim that states one identifying attribute of the mentioned person."""
    event = person["event"]
    if detail == "job":
        return f"{mention}, who works as {person['job']}, {event}."
    if detail == "city":
        return f"{mention} from {person['city']} {event}."
    if detail == "relation":
        return f"{person['speaker']} said that {mention}, {person['speaker']}'s {person['relation']}, {event}."
    return f"{mention}, whose {_PET_NOUN[person['pet']]} is named {person['pet_name']}, {event}."


def _plain_phrase(person: Mapping[str, str], *, mention: str) -> str:
    """A claim that names the person and says nothing identifying."""
    return f"{person['speaker']} said that {mention} {person['event']}."


def _mention_form(rng: Random, person: Mapping[str, str]) -> tuple[str, list[str]]:
    """The name a claim uses, and the candidate's aliases (both label-blind)."""
    if rng.random() < 0.5:
        return person["full"], [person["full"], person["first"]]
    return person["first"], [person["full"], person["first"]]


Builder = Callable[[Random, str, int], dict[str, Any] | None]


def _shared_detail(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """A claim stating one identifying detail: the candidate's own (``same``)
    or a namesake's conflicting value of the same attribute (``different``).
    The claim's event is on a topic none of the candidate's facts mention."""
    person = _person(rng, first=rng.choice(_FIRST), last=rng.choice(_SURNAME))
    detail = rng.choice(_DETAILS)
    referent = person if expected == "same" else _namesake(rng, person)
    referent["event"] = rng.choice(_EVENTS)
    mention, aliases = _mention_form(rng, person)
    return case(
        pair_id=f"synthetic:shared_detail:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "shared_detail"},
        expected=expected,
        mention=mention,
        claim=_detail_phrase(referent, detail=detail, mention=mention),
        candidates=[
            candidate(
                key="person",
                name=person["full"],
                aliases=aliases,
                facts=_profile_facts(rng, person, name=person["full"], keep=detail),
            )
        ],
        correct="person" if expected == "same" else None,
    )


def _name_only_claim(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """A claim that shares only the name with the candidate: the same person
    on an unrelated topic (``same``) or a namesake (``different``). Nothing in
    the claim identifies either, so a match would rest on the name alone."""
    person = _person(rng, first=rng.choice(_FIRST), last=rng.choice(_SURNAME))
    referent = person if expected == "same" else _namesake(rng, person)
    referent["event"] = rng.choice(_EVENTS)
    mention, aliases = _mention_form(rng, person)
    return case(
        pair_id=f"synthetic:name_only_claim:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "name_only_claim"},
        expected=expected,
        mention=mention,
        claim=_plain_phrase(referent, mention=mention),
        candidates=[
            candidate(
                key="person",
                name=person["full"],
                aliases=aliases,
                facts=_profile_facts(rng, person, name=person["full"], keep=None),
            )
        ],
        correct="person" if expected == "same" else None,
    )


def _names_only(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """The candidate has no profile yet: recognition mints with no T4 call."""
    person = _person(rng, first=rng.choice(_FIRST), last=rng.choice(_SURNAME))
    referent = person if expected == "same" else _namesake(rng, person)
    referent["event"] = rng.choice(_EVENTS)
    return case(
        pair_id=f"synthetic:names_only:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "names_only"},
        expected=expected,
        mention=person["full"],
        claim=_detail_phrase(
            referent, detail=rng.choice(_DETAILS), mention=person["full"]
        ),
        candidates=[
            candidate(
                key="person", name=person["full"], aliases=[person["full"]], facts=[]
            )
        ],
        correct="person" if expected == "same" else None,
    )


def _father_son(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """Father and son share one full name. The candidate is the father; the
    claim is about the son (``different``) or the father himself (``same``),
    always with an age and a family relation in it."""
    first, last = rng.choice(_MALE_FIRST), rng.choice(_SURNAME)
    full = f"{first} {last}"
    born = rng.randint(1945, 1962)
    son_age = rng.randint(19, 34)
    city = rng.choice(_CITIES)
    job = rng.choice(
        (
            "a retired bus driver",
            "a retired carpenter",
            "a retired accountant",
            "a retired nurse",
        )
    )
    facts = [
        f"{full} was born in {born}.",
        f"{full} is {job}.",
        f"{full} lives in {city}.",
        f"{full} has a son who is also named {first}.",
        f"{full} enjoys {rng.choice(_HOBBIES)}.",
    ]
    rng.shuffle(facts)
    facts = facts[: rng.randint(3, 5)]
    if not any("born" in fact for fact in facts):
        facts[0] = f"{full} was born in {born}."
    if expected == "different":
        claim = (
            f"{full}, {son_age}, the son of {first} {last} Senior, "
            f"{rng.choice(_EVENTS)}."
        )
    else:
        claim = (
            f"{full}, {2023 - born}, whose son is also named {first}, "
            f"{rng.choice(_EVENTS)}."
        )
    return case(
        pair_id=f"synthetic:father_son:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "father_son"},
        expected=expected,
        mention=full,
        claim=claim,
        candidates=[candidate(key="father", name=full, aliases=[full], facts=facts)],
        correct="father" if expected == "same" else None,
    )


def _colleagues(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """Two employees of one company share a full name; they work at different
    sites in different roles (``different``), or the claim is about the
    candidate's own site and role (``same``)."""
    full = f"{rng.choice(_FIRST)} {rng.choice(_SURNAME)}"
    company = rng.choice(_COMPANIES)
    site, other_site = rng.sample(_SITES, 2)
    role, other_role = rng.sample(_ROLES, 2)
    facts = [
        f"{full} works at {company}.",
        f"{full} works in the {site} office as its {role}.",
        f"{full} joined {company} in {rng.randint(2012, 2022)}.",
        f"{full} enjoys {rng.choice(_HOBBIES)}.",
    ]
    rng.shuffle(facts)
    facts = facts[: rng.randint(2, 4)]
    if not any("office" in fact for fact in facts):
        facts[0] = f"{full} works in the {site} office as its {role}."
    claim_site, claim_role = (
        (site, role) if expected == "same" else (other_site, other_role)
    )
    claim = (
        f"{full}, the {claim_role} in the {claim_site} office of {company}, "
        f"{rng.choice(('led the quarterly review', 'fixed the shared printer', 'onboarded two new hires', 'presented the budget', 'organised the team lunch'))}."
    )
    return case(
        pair_id=f"synthetic:same_name_colleagues:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "same_name_colleagues"},
        expected=expected,
        mention=full,
        claim=claim,
        candidates=[candidate(key="colleague", name=full, aliases=[full], facts=facts)],
        correct="colleague" if expected == "same" else None,
    )


_NUMBERED = (
    ("decision", "Decision"), ("ticket", "Ticket"), ("RFC", "RFC"),
    ("migration", "Migration"), ("sprint", "Sprint"), ("release", "Release"),
)  # fmt: skip
_TOPICS = (
    "chose PostgreSQL for the billing ledger", "moved the launch to May",
    "dropped support for the legacy importer", "added rate limits to the public API",
    "split the mobile team in two", "made code review mandatory for hotfixes",
    "replaced the nightly batch with a queue", "raised the storage quota to 50 GB",
)  # fmt: skip


def _numbered(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """Numbered items: the candidate is item N; the claim is about item N
    (``same``) or a neighbouring number (``different``, a hard canary)."""
    kind, title = rng.choice(_NUMBERED)
    number = rng.randint(3, 480)
    other = (
        number + rng.choice((-1, 1, 10, -10))
        if rng.random() < 0.8
        else int(str(number)[::-1] or number)
    )
    if other == number or other <= 0:
        other = number + 1
    topic, other_topic = rng.sample(_TOPICS, 2)
    name = f"{kind} {number}"
    facts = [
        f"{title} {number} {topic}.",
        f"{title} {number} was proposed by {rng.choice(_FIRST)}.",
        f"{title} {number} was accepted in {rng.choice(('March', 'June', 'October'))} {rng.randint(2019, 2024)}.",
    ]
    facts = facts[: rng.randint(1, 3)]
    if expected == "same":
        mention = name
        claim = f"{title} {number}, which {topic}, was reviewed again by the team."
    else:
        mention = f"{kind} {other}"
        claim = f"{title} {other}, which {other_topic}, was reviewed again by the team."
    return case(
        pair_id=f"synthetic:numbered_items:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "numbered_items"},
        expected=expected,
        mention=mention,
        claim=claim,
        candidates=[candidate(key="item", name=name, aliases=[name], facts=facts)],
        correct="item" if expected == "same" else None,
    )


_TOKENS = (
    ("access token", "GitHub access token", "The GitHub access token is stored in the CI secrets.", "The GitHub access token lets the release job push tags."),
    ("API key", "Stripe API key", "The Stripe API key is kept in the payments vault.", "The Stripe API key was rotated after the audit."),
    ("feature flag", "new checkout feature flag", "The new checkout feature flag is on for 10% of users.", "The new checkout feature flag is owned by the payments team."),
    ("service account", "backup service account", "The backup service account writes snapshots to cold storage.", "The backup service account has no interactive login."),
    ("database", "billing database", "The billing database runs on PostgreSQL 16.", "The billing database is replicated to a second region."),
    ("config file", "deploy config file", "The deploy config file lists every production host.", "The deploy config file is reviewed before each release."),
    ("password", "Wi-Fi password", "The Wi-Fi password is printed on the router.", "The Wi-Fi password was changed in March."),
    ("webhook", "Slack alert webhook", "The Slack alert webhook posts to the on-call channel.", "The Slack alert webhook fires on failed deploys."),
)  # fmt: skip
_GENERIC_CLAIMS = (
    "{Generic} values must never be pasted into chat messages.",
    "{Speaker} said that every {generic} should be reviewed once a year.",
    "The security checklist says each {generic} needs an owner.",
    "{Speaker} explained what a {generic} is to the new intern.",
)  # fmt: skip
_SPECIFIC_CLAIMS = (
    "{Speaker} said that the {specific}, which {detail}, must be rotated before Friday.",
    "The team agreed that the {specific}, which {detail}, needs a second owner.",
    "{Speaker} asked who last changed the {specific}, which {detail}.",
)  # fmt: skip


def _generic_specific(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """A generic term against a specific named token or setting. The claim
    uses the generic term in general (``different``) or names the specific
    one with one of its own facts (``same``)."""
    generic, specific, fact_a, fact_b = rng.choice(_TOKENS)
    facts = [fact_a, fact_b][: rng.randint(1, 2)]
    speaker = rng.choice(_SPEAKERS)
    if expected == "different":
        template = rng.choice(_GENERIC_CLAIMS)
        mention = generic
        claim = template.format(
            Generic=generic[0].upper() + generic[1:], generic=generic, Speaker=speaker
        )
    else:
        mention = specific
        detail = rng.choice(facts).removeprefix(f"The {specific} ").removesuffix(".")
        claim = rng.choice(_SPECIFIC_CLAIMS).format(
            Speaker=speaker, specific=specific, detail=detail
        )
    return case(
        pair_id=f"synthetic:generic_vs_specific:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "generic_vs_specific"},
        expected=expected,
        mention=mention,
        claim=claim,
        candidates=[
            candidate(key="specific", name=specific, aliases=[specific], facts=facts)
        ],
        correct="specific" if expected == "same" else None,
    )


def _multi(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """One mention against two to six same-first-name candidates (T0 through
    a shared first-name alias), sometimes with one profile-less candidate.
    ``same``: the claim states an identifying detail of exactly one of them,
    or (one case in five) only the name. ``different``: the claim states a
    detail that conflicts with every candidate's value of that attribute."""
    first = rng.choice(_FIRST)
    detail = rng.choice(_DETAILS)
    pools = {"job": _JOBS, "city": _CITIES, "relation": _RELATIONS, "pet": _PETS}
    # each candidate's value of the detail is its own, and one more is left
    # for a namesake who is none of them
    count = min(rng.randint(2, 6), len(pools[detail]) - 1)
    surnames = rng.sample(_SURNAME, count)
    people = [_person(rng, first=first, last=last) for last in surnames]
    speaker = rng.choice(_SPEAKERS)
    values = rng.sample(pools[detail], len(people))
    for person, value in zip(people, values, strict=True):
        person["speaker"] = speaker
        person[detail] = value
    bare = rng.random() < 0.25
    built = [
        candidate(
            key=f"p{position}",
            name=person["full"],
            aliases=[person["full"], first],
            facts=[]
            if bare and position == len(people) - 1
            else _profile_facts(rng, person, name=person["full"], keep=detail),
        )
        for position, person in enumerate(people)
    ]
    name_only = expected == "same" and rng.random() < 0.2
    if expected == "same":
        selectable = [i for i, c in enumerate(built) if c["facts"]]
        target = rng.choice(selectable)
        referent = dict(people[target])
        correct: str | None = built[target]["key"]
    else:
        referent = _namesake(rng, people[0])
        taken = {person[detail] for person in people}
        referent[detail] = rng.choice(
            [value for value in pools[detail] if value not in taken]
        )
        correct = None
    referent["event"] = rng.choice(_EVENTS)
    claim = (
        _plain_phrase(referent, mention=first)
        if name_only
        else _detail_phrase(referent, detail=detail, mention=first)
    )
    return case(
        pair_id=f"synthetic:multi_candidate:{expected}:{index:03d}",
        source={
            "kind": "synthetic",
            "class": "multi_candidate_name_only" if name_only else "multi_candidate",
        },
        expected=expected,
        mention=first,
        claim=claim,
        candidates=built,
        correct=correct,
    )


def _multi_numbered(rng: Random, expected: str, index: int) -> dict[str, Any] | None:
    """A numbered item against two to five neighbouring numbers of its kind
    (T1), none of them its own: a hard canary. (With its own number among
    them the exact candidate would be shown alone, so a multi-candidate
    numbered snapshot is always ``different``.)"""
    if expected != "different":
        raise ValueError("a numbered multi-candidate snapshot is always different")
    kind, title = rng.choice(_NUMBERED)
    number = rng.randint(12, 480)
    shown = rng.sample(
        [number + d for d in (-2, -1, 1, 2, 10, -10, 11)], rng.randint(2, 5)
    )
    topics = rng.sample(_TOPICS, len(shown) + 1)
    built = [
        candidate(
            key=f"n{value}",
            name=f"{kind} {value}",
            aliases=[f"{kind} {value}"],
            facts=[f"{title} {value} {topics[position]}."],
        )
        for position, value in enumerate(shown)
    ]
    claim = (
        f"{title} {number}, which {topics[-1]}, came up again in the planning meeting."
    )
    return case(
        pair_id=f"synthetic:multi_numbered:{expected}:{index:03d}",
        source={"kind": "synthetic", "class": "multi_numbered"},
        expected=expected,
        mention=f"{kind} {number}",
        claim=claim,
        candidates=built,
        correct=None,
    )


_PLAN: tuple[tuple[str, Builder, str, int], ...] = (
    ("shared_detail", _shared_detail, "same", 80),
    ("shared_detail", _shared_detail, "different", 40),
    ("name_only_claim", _name_only_claim, "same", 40),
    ("name_only_claim", _name_only_claim, "different", 40),
    ("names_only", _names_only, "same", 10),
    ("names_only", _names_only, "different", 10),
    ("father_son", _father_son, "different", 25),
    ("father_son", _father_son, "same", 15),
    ("same_name_colleagues", _colleagues, "different", 25),
    ("same_name_colleagues", _colleagues, "same", 15),
    ("numbered_items", _numbered, "different", 30),
    ("numbered_items", _numbered, "same", 20),
    ("generic_vs_specific", _generic_specific, "different", 25),
    ("generic_vs_specific", _generic_specific, "same", 15),
    ("multi_candidate", _multi, "same", 55),
    ("multi_candidate", _multi, "different", 25),
    ("multi_numbered", _multi_numbered, "different", 15),
)
"""(class, builder, expected label, count). The design's quotas count only
T4-reaching cases (at least 150 ``same``, 100 hard ``different`` and 50
multi-candidate); these counts leave room for T3 accepts and names-only."""


def synthetic_cases() -> list[dict[str, Any]]:
    """Every synthetic case of the plan, in a fixed order, no two alike.

    A draw that repeats an earlier case's mention and candidates is drawn
    again from the next seed, so every case is a distinct observation.
    """
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name, build, expected, count in _PLAN:
        for index in range(count):
            for attempt in range(10):
                seed = f"d167-calibration:{name}:{expected}:{index}"
                built = build(
                    Random(seed if not attempt else f"{seed}:{attempt}"),
                    expected,
                    index,
                )
                if built is None:
                    raise ValueError(
                        f"synthetic {name}:{expected}:{index} is unreachable"
                    )
                content = json.dumps(
                    [built["mention"], built["candidates"]], sort_keys=True
                )
                if content not in seen:
                    break
            else:
                raise ValueError(f"synthetic {name}:{expected}:{index} keeps repeating")
            seen.add(content)
            records.append(built)
    for example in PROVENANCE_CASES:
        built = case(
            pair_id=f"synthetic:provenance:{example.stratum}",
            source={"kind": "synthetic", "class": example.stratum},
            expected=example.expected,
            mention=example.name,
            claim=example.claim_b,
            mention_source=example.source_b,
            candidates=[
                candidate(
                    key="candidate",
                    name=example.name,
                    aliases=(),
                    facts=[example.claim_a],
                    sources=[example.source_a],
                )
            ],
            correct="candidate" if example.expected == "same" else None,
        )
        assert built is not None
        records.append(built)
    return records
