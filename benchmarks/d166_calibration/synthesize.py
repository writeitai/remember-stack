"""Deterministic synthetic pairs for the D166 §11 failure classes.

Every pair is rendered through the engine's own ``render_state`` and
``profile_summary``, so it has exactly the shape Jev sees for a stored pair.
Names are invented. The label is known by construction (``expected``);
the fixture's ``label`` stays empty until ``merge-labels`` sets it.

Main stratum, where every pair's fact counts are drawn alike for both labels
(one record with one to four facts, the other with one to eight):

- hard negatives (``different``): ``same_first_name`` (two people who share
  a first name), ``same_name_other_role`` (one full name, a different role and
  relation to the speaker), ``family_member`` (two relatives who share a
  surname; the relation between them, when one record shows it, is a linking
  fact), ``endpoint_vs_service`` (an API endpoint and the service implementing
  it), ``numbered_decisions`` (two numbered decisions such as D12 and D21),
  ``provider_vs_product`` (a company and the hosted product it runs) and
  ``person_vs_group_or_event`` (a person and a group or event named after
  them);
- hard positives (``same``): ``possessive`` and ``thin_profile_fragment``;
- both labels: ``nickname`` (a short name for the same person, or for a
  namesake), ``inflection`` (singular and plural names of one recurring group,
  or of two groups) and ``abbreviation`` (an organisation and its initials, or
  another organisation with the same initials).

Guarded stratum, built with both labels so that neither the number of facts,
the facts the two records share nor their names give the label away:

- ``established_same_name`` (hub guard: both records span more documents than
  ``hub_document_cap``): two established records sharing a name, with five
  to eight facts each, built as one person's two halves or as two people;
- ``many_document_fragments`` (hub guard): a record with two to four facts
  beside a fuller one, a fragment of the same person or of a namesake;
- ``large_closure`` (closure guard: both closures hold more than
  ``max_closure_members`` entities, each in at most three documents): two
  records with many alias spellings and two to eight facts each.

A ``same`` pair's two records draw their facts from one person, sharing
anywhere from none to all of the smaller record's facts. A ``different``
pair's records describe two namesakes who may share a hobby, a city or the
speaker, so some facts can coincide.
"""

from collections.abc import Callable
from random import Random
from typing import Any
from typing import cast

from benchmarks.d166_calibration.provenance_cases import CASES as PROVENANCE_CASES
from rememberstack.core.source_provenance import Provenance
from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import render_identity_sources
from rememberstack.spine.identity_convergence import render_state
from rememberstack.spine.profile_refresher import PROFILE_SALIENT_FACT_LIMIT
from rememberstack.spine.profile_refresher import profile_summary

_FIRST = (
    "Maria", "Jon", "Gina", "Joanna", "Nate", "Audrey", "Evan", "Calvin",
    "Deborah", "Jolene", "Priya", "Tomas", "Lena", "Omar", "Hazel", "Felix",
    "Ines", "Rafael", "Mira", "Dante", "Keiko", "Leon", "Sofia", "Ivan",
    "Nadia", "Bruno", "Clara", "Mateo", "Elsa", "Kofi",
)  # fmt: skip
_SURNAME = (
    "Okafor", "Lindqvist", "Moreau", "Castellano", "Brennan", "Haddad",
    "Novak", "Takeda", "Abernathy", "Quintero", "Fairbanks", "Delacroix",
    "Mbeki", "Sorensen", "Varga", "Ellery", "Pemberton", "Rasmussen",
)  # fmt: skip
_SPEAKERS = ("Caroline", "Melanie", "Tim", "Andrew", "Sam", "Dave")
_JOBS = (
    "a nurse", "a carpenter", "a high-school chemistry teacher", "a barista",
    "a software tester", "a paramedic", "a librarian", "a dog groomer",
    "a wedding photographer", "a bus driver", "an accountant", "a florist",
)  # fmt: skip
_CITIES = (
    "Portland", "Tucson", "Halifax", "Leeds", "Brisbane", "Duluth",
    "Asheville", "Galway", "Boise", "Savannah", "Winnipeg", "Dundee",
)  # fmt: skip
_HOBBIES = (
    "pottery", "trail running", "birdwatching", "salsa dancing", "baking sourdough",
    "rock climbing", "knitting", "chess", "kayaking", "community theatre",
    "gardening", "playing the cello",
)  # fmt: skip
_PETS = ("a beagle", "two cats", "a parrot", "a rescue greyhound", "a tortoise")
_PET_NAMES = ("Biscuit", "Pepper", "Juno", "Mochi", "Rufus", "Clementine")
_RELATIONS = (
    "older sibling", "coworker", "neighbour", "college roommate", "cousin",
    "yoga instructor", "landlord", "childhood friend",
)  # fmt: skip
_NICKNAMES = (
    ("Katherine", "Kate"), ("William", "Bill"), ("Robert", "Bob"),
    ("Elizabeth", "Liz"), ("Jonathan", "Jon"), ("Margaret", "Maggie"),
    ("Alexander", "Alex"), ("Rebecca", "Becky"), ("Michael", "Mike"),
    ("Jennifer", "Jen"), ("Nathaniel", "Nate"), ("Deborah", "Deb"),
    ("Samantha", "Sam"), ("Timothy", "Tim"), ("Gabriel", "Gabe"),
    ("Theodore", "Teddy"), ("Victoria", "Tori"), ("Patricia", "Patty"),
)  # fmt: skip
_GROUPS = (
    "pottery class", "salsa lesson", "book club meeting", "climbing session",
    "choir rehearsal", "cooking workshop", "chess tournament", "art class",
)  # fmt: skip
_PLURAL = {
    "class": "classes", "lesson": "lessons", "meeting": "meetings",
    "session": "sessions", "rehearsal": "rehearsals", "workshop": "workshops",
    "tournament": "tournaments",
}  # fmt: skip
_ORG_WORDS = (
    ("Northbridge", "Community", "College"), ("Harbor", "Valley", "Animal Rescue"),
    ("Lakeside", "Youth", "Theatre"), ("Riverside", "Food", "Bank"),
    ("Silver", "Pine", "Hospital"), ("Eastgate", "Climbing", "Gym"),
    ("Westfield", "Pottery", "Studio"), ("Cedar", "Hills", "Library"),
    ("Bayview", "Rowing", "Club"), ("Granite", "Peak", "Academy"),
)  # fmt: skip
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Saturday")

# (class, stratum, expected label, count, guard): the plan's minimums are
# ≥ 150 `same` and ≥ 100 hard `different` in the main stratum, ≥ 130 `same` and
# ≥ 60 hard `different` in the guarded one, oversampled because real pairs may
# be few.
_PLAN: tuple[tuple[str, str, str, int, str | None], ...] = (
    ("same_first_name", "main", "different", 25, None),
    ("same_name_other_role", "main", "different", 20, None),
    ("family_member", "main", "different", 20, None),
    ("nickname", "main", "different", 10, None),
    ("nickname", "main", "same", 30, None),
    ("possessive", "main", "same", 30, None),
    ("inflection", "main", "different", 10, None),
    ("inflection", "main", "same", 30, None),
    ("abbreviation", "main", "different", 15, None),
    ("abbreviation", "main", "same", 30, None),
    ("thin_profile_fragment", "main", "same", 40, None),
    ("endpoint_vs_service", "main", "different", 15, None),
    ("numbered_decisions", "main", "different", 15, None),
    ("provider_vs_product", "main", "different", 15, None),
    ("person_vs_group_or_event", "main", "different", 15, None),
    ("established_same_name", "guarded", "different", 45, "hub"),
    ("established_same_name", "guarded", "same", 45, "hub"),
    ("many_document_fragments", "guarded", "different", 20, "hub"),
    ("many_document_fragments", "guarded", "same", 50, "hub"),
    ("large_closure", "guarded", "different", 30, "closure"),
    ("large_closure", "guarded", "same", 40, "closure"),
)


def synthesize() -> list[dict[str, Any]]:
    """Every synthetic pair of the plan, in a fixed order."""
    records: list[dict[str, Any]] = []
    for name, stratum, expected, count, guard in _PLAN:
        build = _BUILDERS[name]
        for index in range(count):
            rng = Random(f"d166-calibration:{name}:{expected}:{index}")
            entity_a, entity_b, linking, evidence = build(rng, expected)
            conversation = rng.randint(1, 99)
            for entity in (entity_a, entity_b):
                _title(entity, conversation=conversation)
            if rng.random() < 0.5:  # neither side is always the fuller record
                entity_a, entity_b = entity_b, entity_a
            state = render_state(entity_a=entity_a, entity_b=entity_b, linking=linking)
            members, documents = _closure_sizes(rng, guard=guard)
            records.append(
                {
                    "pair_id": f"synthetic:{name}:{expected}:{index:03d}",
                    "source": {"kind": "synthetic", "class": name},
                    "stratum": stratum,
                    "guard": guard,
                    "nominated_by": [],
                    "similarity_band": f"synthetic:{name}",
                    "closure_members": members,
                    "closure_documents": documents,
                    "expected": expected,
                    "evidence": evidence,
                    "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                    "renderer": IDENTITY_STATE_RENDERER_VERSION,
                    "states": {"ab": state, "ba": _swap_state(state)},
                }
            )
    limit = IdentityConvergenceSettings.model_construct().max_chars_per_text
    for example in PROVENANCE_CASES:
        state = render_state(
            entity_a=_provenance_entity(
                example.name, example.claim_a, example.source_a, limit=limit
            ),
            entity_b=_provenance_entity(
                example.name, example.claim_b, example.source_b, limit=limit
            ),
            linking=[],
        )
        records.append(
            {
                "pair_id": f"synthetic:provenance:{example.stratum}",
                "source": {"kind": "synthetic", "class": example.stratum},
                "stratum": "main",
                "guard": None,
                "nominated_by": [],
                "similarity_band": f"synthetic:{example.stratum}",
                "closure_members": [1, 1],
                "closure_documents": [1, 1],
                "expected": example.expected,
                "evidence": None
                if example.expected == "same"
                else {
                    "kind": "container"
                    if example.stratum == "cross_container_same_name"
                    else "identifier",
                    "facts": [example.claim_a, example.claim_b],
                },
                "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                "renderer": IDENTITY_STATE_RENDERER_VERSION,
                "states": {"ab": state, "ba": _swap_state(state)},
            }
        )
    return records


def _provenance_entity(
    name: str, claim: str, provenance: Provenance, *, limit: int
) -> dict[str, object]:
    return {
        "names": [name],
        "profile": profile_summary(salient_facts=(claim,)),
        "facts": [claim],
        "sources": render_identity_sources(
            sources=[(claim, provenance)], max_chars_per_text=limit
        ),
    }


def _closure_sizes(rng: Random, *, guard: str | None) -> tuple[list[int], list[int]]:
    """Closure member and distinct-document counts that trip exactly ``guard``.

    The defaults are ``hub_document_cap`` 3 and ``max_closure_members`` 50.
    """
    if guard == "hub":
        return (
            [rng.randint(1, 4), rng.randint(1, 4)],
            [rng.randint(5, 24), rng.randint(5, 24)],
        )
    if guard == "closure":
        return (
            [rng.randint(51, 120), rng.randint(51, 120)],
            [rng.randint(1, 3), rng.randint(1, 3)],
        )
    return [1, 1], [rng.randint(1, 3), rng.randint(1, 2)]


# --- real splits: genuine same-referent pairs in the real format -----------------

REAL_SPLIT_MIN_FACTS = 2
"""A root needs two facts and two sources so each fragment gets one of each."""


def real_splits(*, extracted: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Genuine ``same`` pairs rendered exactly like real pairs (``real_split``).

    Each profiled root seen in the stores' extracted pairs with at least two
    salient facts and two sources is split into two disjoint fragments: its
    facts are divided between them (fragment sizes drawn from the main
    stratum's sampler), each fragment keeps the real sources of its own facts
    (so the real LoCoMo titles), and the second fragment shows a random
    subset of the root's real names when it has aliases. Both fragments are
    rendered through the engine's ``render_state`` and ``profile_summary``.
    The label is ``same`` by construction: both fragments are one root.
    Without these, every pair with a real title would be a nominated
    look-alike, and "a LoCoMo title means `different`" would pass the
    cannot-link bound without reading any evidence.
    """
    roots: dict[tuple[str, str], dict[str, Any]] = {}
    for record in extracted:
        store, low, high = str(record["pair_id"]).split(":")
        state = record["states"]["ab"]
        roots[(store, low)] = state["entity_a"]
        roots[(store, high)] = state["entity_b"]
    limit = IdentityConvergenceSettings.model_construct().max_chars_per_text
    records = []
    for (store, root_id), root in sorted(roots.items()):
        facts, sources = list(root["facts"]), list(root["sources"])
        if len(facts) < REAL_SPLIT_MIN_FACTS or len(sources) < REAL_SPLIT_MIN_FACTS:
            continue
        rng = Random(f"d166-calibration:real_split:{store}:{root_id}")
        size_a = rng.randint(1, min(MAIN_COUNTS[0][1], len(facts) - 1))
        size_b = rng.randint(1, min(MAIN_COUNTS[1][1], len(facts) - size_a))
        # sources belong to the first facts (one each); give each side one
        sourced = rng.sample(range(len(sources)), 2)
        rest = rng.sample(
            [index for index in range(len(facts)) if index not in sourced],
            size_a + size_b - 2,
        )
        picked_a = [sourced[0], *rest[: size_a - 1]]
        picked_b = [sourced[1], *rest[size_a - 1 :]]
        names = list(root["names"])
        names_b = (
            rng.sample(names, rng.randint(1, len(names))) if len(names) > 1 else names
        )

        entity_a, entity_b = (
            _fragment(
                facts=facts, sources=sources, picked=picked, names=chosen, limit=limit
            )
            for picked, chosen in ((picked_a, names), (picked_b, names_b))
        )
        if rng.random() < 0.5:
            entity_a, entity_b = entity_b, entity_a
        state = render_state(entity_a=entity_a, entity_b=entity_b, linking=[])
        records.append(
            {
                "pair_id": f"real_split:{store}:{root_id}",
                "source": {"kind": "real_split", "store": store, "class": "real_split"},
                "stratum": "main",
                "guard": None,
                "nominated_by": [],
                "similarity_band": "real_split",
                "expected": "same",
                "evidence": None,
                "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                "renderer": IDENTITY_STATE_RENDERER_VERSION,
                "states": {"ab": state, "ba": _swap_state(state)},
            }
        )
    return records


def _fragment(
    *,
    facts: list[str],
    sources: list[Any],
    picked: list[int],
    names: list[str],
    limit: int,
) -> dict[str, object]:
    """One fragment of a real root: its picked facts, their sources, a profile."""
    kept = [facts[index] for index in sorted(picked)]
    return {
        "names": names,
        "profile": profile_summary(salient_facts=tuple(kept))[:limit],
        "facts": kept,
        "sources": [sources[index] for index in sorted(picked) if index < len(sources)],
    }


# --- people and their facts ---------------------------------------------------


def _person(rng: Random, *, first: str, last: str) -> dict[str, str]:
    """One invented person's attributes."""
    return {
        "first": first,
        "last": last,
        "job": rng.choice(_JOBS),
        "city": rng.choice(_CITIES),
        "hobby": rng.choice(_HOBBIES),
        "pet": rng.choice(_PETS),
        "pet_name": rng.choice(_PET_NAMES),
        "relation": rng.choice(_RELATIONS),
        "speaker": rng.choice(_SPEAKERS),
        "year": str(rng.randint(2014, 2022)),
        "born": str(rng.randint(1950, 2002)),
    }


def _differ(rng: Random, person: dict[str, str]) -> dict[str, str]:
    """Another person with the same name whose every attribute differs."""
    other = _person(rng, first=person["first"], last=person["last"])
    for key, pool in (
        ("job", _JOBS),
        ("city", _CITIES),
        ("hobby", _HOBBIES),
        ("pet", _PETS),
        ("relation", _RELATIONS),
    ):
        other[key] = rng.choice([value for value in pool if value != person[key]])
    # born five or more years apart: one person cannot have both birth years
    other["born"] = str(
        rng.choice(
            [year for year in range(1950, 2003) if abs(year - int(person["born"])) >= 5]
        )
    )
    return other


def _facts(person: dict[str, str], *, subject: str) -> list[str]:
    """All facts about a person, most salient first."""
    return [
        f"{subject} works as {person['job']}.",
        f"{subject} lives in {person['city']}.",
        f"{subject} is {person['speaker']}'s {person['relation']}.",
        f"{subject} enjoys {person['hobby']}.",
        f"{subject} has {person['pet']}; one of them is named {person['pet_name']}.",
        f"{subject} moved to {person['city']} in {person['year']}.",
        f"{subject} told {person['speaker']} about a weekend of {person['hobby']}.",
        f"{subject} recommended a {person['hobby']} meetup to {person['speaker']}.",
    ]


def _entity(
    rng: Random, *, names: list[str], facts: list[str], speaker: str
) -> dict[str, object]:
    """The §7.1 payload of one record, its sources drawn from 30 sessions.

    Each source claim is a plain sentence, as stored claims are. Its title is
    completed by ``synthesize`` with the pair's one conversation number:
    ``Conversation <n> — session D<k>``, shaped like a real title without
    claiming a real conversation. Real LoCoMo conversations have 19 to 32
    sessions.
    """
    del speaker
    facts = facts[:PROFILE_SALIENT_FACT_LIMIT]
    sources = []
    for fact in facts[:3]:
        session = rng.randint(1, 30)
        sources.append(
            {
                "claim": fact,
                "title": f"session D{session}",
                "date": f"2023-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
            }
        )
    return {
        "names": names,
        "profile": profile_summary(salient_facts=tuple(facts)),
        "facts": facts,
        "sources": sources,
    }


def _title(entity: dict[str, object], *, conversation: int) -> None:
    """Complete each source title with the pair's conversation number."""
    sources = cast(list[dict[str, str]], entity["sources"])
    for source in sources:
        source["title"] = f"Conversation {conversation} — {source['title']}"


def _pick_person(rng: Random) -> dict[str, str]:
    return _person(rng, first=rng.choice(_FIRST), last=rng.choice(_SURNAME))


Built = tuple[dict[str, object], dict[str, object], list[str], dict[str, Any] | None]
"""Both records' payloads, the linking facts, and for a hard negative the two
facts (one per record) that show two referents."""


MAIN_COUNTS = ((1, 4), (1, 8))
"""Fact-count ranges of a main-stratum pair's two records, for either label."""


def _split(
    rng: Random,
    *,
    pools: tuple[list[str], list[str]],
    same: bool,
    counts: tuple[tuple[int, int], tuple[int, int]],
) -> tuple[list[str], list[str]]:
    """Each record's facts, drawn the same way whatever the label.

    The two pools are rank-ordered fact lists. For ``same`` they describe one
    referent (aligned by index, possibly under different names), and the two
    records share anywhere from none to all of the smaller record's facts; for
    ``different`` each record draws from its own referent's pool and always
    keeps that pool's first fact, which every builder makes a fact that shows
    two referents (a different place, role, relation or timeline), so the
    rendered pair never loses the evidence behind its label.
    """
    size_a, size_b = (rng.randint(*bounds) for bounds in counts)
    if same:
        total = len(pools[0])
        overlap = rng.randint(max(0, size_a + size_b - total), min(size_a, size_b))
        order = rng.sample(range(total), total)
        picked_a = order[:size_a]
        picked_b = order[:overlap] + order[size_a : size_a + size_b - overlap]
    else:
        picked_a = [0, *rng.sample(range(1, len(pools[0])), size_a - 1)]
        picked_b = [0, *rng.sample(range(1, len(pools[1])), size_b - 1)]
    return (
        [pools[0][index] for index in sorted(picked_a)],
        [pools[1][index] for index in sorted(picked_b)],
    )


EVIDENCE_KINDS = ("birth_year", "start_year", "founded_year", "link")
"""How a hard negative proves two referents:

- ``birth_year``, ``start_year``, ``founded_year``: each record states a year
  that cannot both be true of one referent (two people born five or more
  years apart; one group first running, or one organisation founded, in two
  different years);
- ``link``: one record states a relation between the two (a father and his
  child, a service implementing an endpoint, a decision superseding another,
  a company operating a product, a person hosting an event), which one
  referent cannot have with itself.
"""


def _evidence(
    *, pools: tuple[list[str], list[str]], same: bool, kind: str, holder: int = 1
) -> dict[str, Any] | None:
    """A hard negative's decisive evidence, which ``_split`` always keeps.

    For a year kind it is each pool's first fact; for ``link`` it is the
    first fact of the pool ``holder`` that states the relation. Nothing for a
    ``same`` pair.
    """
    if same:
        return None
    if kind == "link":
        return {"kind": kind, "facts": [pools[holder][0]]}
    return {"kind": kind, "facts": [pools[0][0], pools[1][0]]}


def _namesake(rng: Random, person: dict[str, str]) -> dict[str, str]:
    """Another person with the same name, who may share some evidence."""
    other = _differ(rng, person)
    for key in ("hobby", "city", "speaker"):
        if rng.random() < 0.4:
            other[key] = person[key]
    return other


def _people(
    rng: Random,
    *,
    one: dict[str, str],
    two: dict[str, str],
    subjects: tuple[str, str],
    names: tuple[list[str], list[str]],
    same: bool,
    linking: str | None = None,
) -> Built:
    """A main-stratum pair of person records."""
    pools = (
        ([linking] if linking else []) + _guarded_facts(one, subject=subjects[0]),
        _guarded_facts(two, subject=subjects[1]),
    )
    facts_a, facts_b = _split(rng, pools=pools, same=same, counts=MAIN_COUNTS)
    return (
        _entity(rng, names=names[0], facts=facts_a, speaker=one["speaker"]),
        _entity(rng, names=names[1], facts=facts_b, speaker=two["speaker"]),
        [linking] if linking in facts_a else [],
        _evidence(
            pools=pools, same=same, kind="link" if linking else "birth_year", holder=0
        ),
    )


# --- main stratum: hard negatives ----------------------------------------------


def _same_first_name(rng: Random, _: str) -> Built:
    one = _pick_person(rng)
    first = one["first"]
    return _people(
        rng,
        one=one,
        two=_namesake(rng, one),
        subjects=(first, first),
        names=([first], [first]),
        same=False,
    )


def _same_name_other_role(rng: Random, _: str) -> Built:
    one = _pick_person(rng)
    full = f"{one['first']} {one['last']}"
    return _people(
        rng,
        one=one,
        two=_namesake(rng, one),
        subjects=(full, full),
        names=([full, one["first"]], [full]),
        same=False,
    )


def _family_member(rng: Random, _: str) -> Built:
    parent = _pick_person(rng)
    child = _differ(rng, parent)
    child["first"] = rng.choice([name for name in _FIRST if name != parent["first"]])
    title = rng.choice(("Mr.", "Mrs."))
    elder = f"{title} {parent['last']}"
    younger = f"{child['first']} {parent['last']}"
    kin = "father" if title == "Mr." else "mother"
    return _people(
        rng,
        one=parent,
        two=child,
        subjects=(elder, younger),
        names=([elder, f"{child['first']}'s {kin}"], [younger, child["first"]]),
        same=False,
        linking=f"{elder} is the {kin} of {younger}.",
    )


# --- main stratum: hard positives, and look-alikes of them ----------------------


def _nickname(rng: Random, expected: str) -> Built:
    full, short = rng.choice(_NICKNAMES)
    one = _person(rng, first=full, last=rng.choice(_SURNAME))
    same = expected == "same"
    return _people(
        rng,
        one=one,
        two=one if same else _namesake(rng, one),
        subjects=(full, short),
        names=([f"{full} {one['last']}", full], [short]),
        same=same,
    )


def _possessive(rng: Random, _: str) -> Built:
    one = _pick_person(rng)
    first = one["first"]
    return _people(
        rng,
        one=one,
        two=one,
        subjects=(first, first),
        names=([first], [f"{first}'s"]),
        same=True,
    )


def _thin_profile_fragment(rng: Random, _: str) -> Built:
    one = _pick_person(rng)
    full = f"{one['first']} {one['last']}"
    fragment = rng.choice((full, one["first"]))
    return _people(
        rng,
        one=one,
        two=one,
        subjects=(full, fragment),
        names=([full], [fragment]),
        same=True,
    )


def _group(rng: Random) -> dict[str, str]:
    """One invented recurring group's attributes."""
    return {
        "speaker": rng.choice(_SPEAKERS),
        "city": rng.choice(_CITIES),
        "day": rng.choice(_WEEKDAYS),
        "teacher": rng.choice(_FIRST),
        "friend": rng.choice(_FIRST),
        "year": str(rng.randint(2019, 2023)),
        "price": str(rng.randint(20, 90)),
        "started": str(rng.randint(2005, 2018)),
    }


def _group_facts(group: dict[str, str], *, name: str) -> list[str]:
    """Eight facts about a recurring group, worded for a singular or plural name.

    The first, the year it first ran, is what proves two groups apart.
    """
    speaker = group["speaker"]
    return [
        f"The {name} first ran in {group['started']}.",
        f"{speaker} goes to the {name} every {group['day']} in {group['city']}.",
        f"{speaker} joined the {name} in {group['year']}.",
        f"{group['teacher']} teaches the {name}.",
        f"{speaker} made new friends at the {name}.",
        f"{speaker} pays {group['price']} dollars a month for the {name}.",
        f"{speaker} invited {group['friend']} to the {name}.",
        f"{speaker} first heard about the {name} from {group['teacher']}.",
    ]


def _inflection(rng: Random, expected: str) -> Built:
    singular = rng.choice(_GROUPS)
    head, noun = singular.rsplit(" ", 1)
    plural = f"{head} {_PLURAL[noun]}"
    one = _group(rng)
    same = expected == "same"
    two = one if same else _other(rng, one, pool=_group)
    pools = (_group_facts(one, name=singular), _group_facts(two, name=plural))
    facts_a, facts_b = _split(rng, pools=pools, same=same, counts=MAIN_COUNTS)
    return (
        _entity(rng, names=[singular], facts=facts_a, speaker=one["speaker"]),
        _entity(
            rng, names=[plural, f"the {plural}"], facts=facts_b, speaker=two["speaker"]
        ),
        [],
        _evidence(pools=pools, same=same, kind="start_year"),
    )


def _organisation(rng: Random) -> dict[str, str]:
    """One invented organisation's attributes."""
    return {
        "speaker": rng.choice(_SPEAKERS),
        "city": rng.choice(_CITIES),
        "friend": rng.choice(_FIRST),
        "year": str(rng.randint(2019, 2023)),
        "founded": str(rng.randint(1950, 2015)),
        "staff": str(rng.randint(5, 400)),
    }


def _organisation_facts(org: dict[str, str], *, name: str) -> list[str]:
    """Eight facts about an organisation, under its full name or its initials.

    The first, its founding year, is what proves two organisations apart.
    """
    speaker = org["speaker"]
    return [
        f"{name} was founded in {org['founded']}.",
        f"{name} is located in {org['city']}.",
        f"{speaker} volunteers at {name} on weekends.",
        f"{name} held a fundraiser in {org['year']}.",
        f"{speaker} met {org['friend']} through {name}.",
        f"{speaker} donated books to {name}.",
        f"{name} has about {org['staff']} staff members.",
        f"{speaker} plans to keep helping {name} next year.",
    ]


def _abbreviation(rng: Random, expected: str) -> Built:
    words = rng.choice(_ORG_WORDS)
    full = " ".join(words)
    short = "".join(word[0] for part in words for word in part.split())
    one = _organisation(rng)
    same = expected == "same"
    two = one if same else _other(rng, one, pool=_organisation)
    pools = (_organisation_facts(one, name=full), _organisation_facts(two, name=short))
    facts_a, facts_b = _split(rng, pools=pools, same=same, counts=MAIN_COUNTS)
    return (
        _entity(rng, names=[full], facts=facts_a, speaker=one["speaker"]),
        _entity(
            rng, names=[short, f"the {short}"], facts=facts_b, speaker=two["speaker"]
        ),
        [],
        _evidence(pools=pools, same=same, kind="founded_year"),
    )


def _other(
    rng: Random, one: dict[str, str], *, pool: Callable[[Random], dict[str, str]]
) -> dict[str, str]:
    """Another group or organisation: every attribute but the speaker differs."""
    while True:
        other = {**pool(rng), "speaker": one["speaker"]}
        if all(other[key] != one[key] for key in one if key != "speaker"):
            return other


# --- main stratum: two related things that are not one -------------------------

_RESOURCES = ("orders", "invoices", "shipments", "accounts", "tickets", "reports")
_TEAMS = ("payments", "platform", "growth", "billing", "search", "identity")
_LANGUAGES = ("Go", "Rust", "Python", "Kotlin", "TypeScript")
_REGIONS = ("eu-west", "us-east", "ap-south", "eu-north")
_TOPICS = (
    "PostgreSQL as the reference database",
    "nightly backups to object storage",
    "a single API gateway",
    "monthly releases",
    "English as the documentation language",
    "OpenTelemetry for tracing",
    "feature flags for every launch",
    "two reviewers for every change",
)
_AREAS = ("storage", "ingestion", "search", "billing", "deployment", "security")
_COMPANY = ("Larkspur", "Quillon", "Brightwater", "Tessaract", "Halvard", "Orrin")
_PRODUCTS = ("Notes", "Drive", "Mail", "Boards", "Forms", "Chat")
_EVENTS = ("birthday party", "book club", "wedding", "running group", "art show")
_MONTHS = ("January", "March", "May", "July", "September", "November")


def _unrelated(
    rng: Random,
    *,
    names: tuple[list[str], list[str]],
    pools: tuple[list[str], list[str]],
    speaker: str,
    link: str | None = None,
) -> Built:
    """A main-stratum ``different`` pair of two related referents.

    ``link`` is a fact in the second pool relating the two; when the second
    record shows it, it is also a linking fact, as the engine would render it.
    """
    facts_a, facts_b = _split(rng, pools=pools, same=False, counts=MAIN_COUNTS)
    return (
        _entity(rng, names=names[0], facts=facts_a, speaker=speaker),
        _entity(rng, names=names[1], facts=facts_b, speaker=speaker),
        [link] if link is not None and link in facts_b else [],
        _evidence(pools=pools, same=False, kind="link"),
    )


def _endpoint_vs_service(rng: Random, _: str) -> Built:
    resource = rng.choice(_RESOURCES)
    version = rng.randint(1, 4)
    endpoint = f"/v{version}/{resource}"
    service = f"{resource.capitalize()} Service"
    speaker = rng.choice(_SPEAKERS)
    link = f"The {service} implements the {endpoint} endpoint."
    return _unrelated(
        rng,
        names=(
            [endpoint, f"the {endpoint} endpoint"],
            [service, f"the {resource} service"],
        ),
        pools=(
            [
                f"The {endpoint} endpoint returns a list of {resource} as JSON.",
                f"The {endpoint} endpoint requires an API key.",
                f"The {endpoint} endpoint allows {rng.randint(10, 500)} requests "
                "a minute.",
                f"The {endpoint} endpoint was added in release {rng.randint(2, 9)}.",
                f"{speaker} reported a timeout on the {endpoint} endpoint.",
                f"The {endpoint} endpoint accepts a page parameter.",
                f"The {endpoint} endpoint is described in the API reference.",
                f"The {endpoint} endpoint returns 404 for an unknown id.",
            ],
            [
                link,
                f"The {service} runs in the {rng.choice(_REGIONS)} region.",
                f"The {service} is owned by the {rng.choice(_TEAMS)} team.",
                f"The {service} is written in {rng.choice(_LANGUAGES)}.",
                f"The {service} stores its data in PostgreSQL.",
                f"{speaker} restarted the {service} on {rng.choice(_WEEKDAYS)}.",
                f"The {service} has {rng.randint(2, 12)} replicas.",
                f"The {service} was deployed in {rng.randint(2019, 2023)}.",
            ],
        ),
        speaker=speaker,
        link=link,
    )


def _decision_facts(rng: Random, *, name: str, topic: str, speaker: str) -> list[str]:
    """Eight facts about one numbered decision; its topic comes first."""
    return [
        f"{name} chooses {topic}.",
        f"{name} was accepted in {rng.choice(_MONTHS)} {rng.randint(2019, 2023)}.",
        f"{name} applies to the {rng.choice(_AREAS)} component.",
        f"{name} was proposed by {rng.choice(_FIRST)}.",
        f"{name} is recorded in the decision log.",
        f"{name} was amended {rng.randint(1, 3)} times.",
        f"{speaker} cited {name} in a design review.",
        f"{name} replaced an older decision.",
    ]


def _numbered_decisions(rng: Random, _: str) -> Built:
    tens, ones = rng.sample(range(1, 10), 2)
    first, second = f"D{tens}{ones}", f"D{ones}{tens}"  # D12 beside D21
    if rng.random() < 0.5:
        second = f"D{tens}{ones + 1 if ones < 9 else ones - 1}"  # D12 beside D13
    speaker = rng.choice(_SPEAKERS)
    topics = rng.sample(_TOPICS, 2)  # two decisions choose two different things
    return _unrelated(
        rng,
        names=([first, f"decision {first}"], [second, f"decision {second}"]),
        pools=(
            _decision_facts(rng, name=first, topic=topics[0], speaker=speaker),
            [
                f"{second} supersedes {first}.",
                *_decision_facts(rng, name=second, topic=topics[1], speaker=speaker),
            ],
        ),
        speaker=speaker,
        link=f"{second} supersedes {first}.",
    )


def _provider_vs_product(rng: Random, _: str) -> Built:
    company = rng.choice(_COMPANY)
    provider = f"{company} Labs"
    product = f"{company} {rng.choice(_PRODUCTS)}"
    speaker = rng.choice(_SPEAKERS)
    link = f"{provider} operates {product}."
    return _unrelated(
        rng,
        names=([provider, company], [product]),
        pools=(
            [
                f"{provider} is a software company based in {rng.choice(_CITIES)}.",
                f"{provider} was founded in {rng.randint(2005, 2018)}.",
                f"{provider} employs about {rng.randint(40, 900)} people.",
                f"{provider} raised a funding round in {rng.randint(2019, 2023)}.",
                f"{speaker} interviewed at {provider}.",
                f"{provider} has an office in {rng.choice(_CITIES)}.",
                f"{provider} publishes an engineering blog.",
                f"{provider} hired a new chief executive.",
            ],
            [
                link,
                f"{product} is a hosted app.",
                f"{product} costs {rng.randint(3, 20)} dollars a month.",
                f"{product} syncs across devices.",
                f"{speaker} uses {product} for work.",
                f"{product} launched in {rng.randint(2019, 2023)}.",
                f"{product} had an outage in {rng.choice(_MONTHS)}.",
                f"{product} has a free tier.",
            ],
        ),
        speaker=speaker,
        link=link,
    )


def _person_vs_group_or_event(rng: Random, _: str) -> Built:
    person = _pick_person(rng)
    first = person["first"]
    event = f"{first}'s {rng.choice(_EVENTS)}"
    speaker = person["speaker"]
    return _unrelated(
        rng,
        names=([first, f"{first} {person['last']}"], [event]),
        pools=(
            _guarded_facts(person, subject=first),
            [
                f"{first} hosted {event}.",
                f"{event} was held in {person['city']} in {rng.choice(_MONTHS)}.",
                f"{speaker} went to {event}.",
                f"{event} had about {rng.randint(8, 60)} people.",
                f"{rng.choice(_FIRST)} organised {event}.",
                f"{speaker} brought snacks to {event}.",
                f"{event} ran late.",
                f"{event} was first held in {rng.randint(2015, 2022)}.",
            ],
        ),
        speaker=speaker,
        link=f"{first} hosted {event}.",
    )


# --- guarded stratum -------------------------------------------------------------


def _established_same_name(rng: Random, expected: str) -> Built:
    return _guarded(rng, expected, counts=((5, 8), (5, 8)), aliases=(1, 3))


def _many_document_fragments(rng: Random, expected: str) -> Built:
    return _guarded(rng, expected, counts=((2, 4), (4, 8)), aliases=(1, 3))


def _large_closure(rng: Random, expected: str) -> Built:
    return _guarded(rng, expected, counts=((2, 8), (2, 8)), aliases=(5, 10))


def _guarded(
    rng: Random,
    expected: str,
    *,
    counts: tuple[tuple[int, int], tuple[int, int]],
    aliases: tuple[int, int],
) -> Built:
    """Two namesake records; one person (``same``) or two (``different``)."""
    one = _pick_person(rng)
    first = one["first"]
    same = expected == "same"
    two = one if same else _namesake(rng, one)
    pools = (_guarded_facts(one, subject=first), _guarded_facts(two, subject=first))
    facts_a, facts_b = _split(rng, pools=pools, same=same, counts=counts)
    return (
        _entity(
            rng,
            names=_aliases(rng, one, count=rng.randint(*aliases)),
            facts=facts_a,
            speaker=one["speaker"],
        ),
        _entity(
            rng,
            names=_aliases(rng, two, count=rng.randint(*aliases)),
            facts=facts_b,
            speaker=two["speaker"],
        ),
        [],
        _evidence(pools=pools, same=same, kind="birth_year"),
    )


def _guarded_facts(person: dict[str, str], *, subject: str) -> list[str]:
    """Eleven facts, most salient first: the birth year, then the eight of
    ``_facts`` and two more. A namesake's birth year differs by five or more
    years, so the first fact is what proves two people."""
    return [
        f"{subject} was born in {person['born']}.",
        *_facts(person, subject=subject),
        f"{subject} volunteers at the {person['city']} food bank on weekends.",
        f"{subject} took up {person['hobby']} in {person['year']}.",
    ]


def _aliases(rng: Random, person: dict[str, str], *, count: int) -> list[str]:
    """``count`` distinct spellings of a person's name, canonical first."""
    first, last = person["first"], person["last"]
    spellings = [
        first,
        f"{first} {last}",
        f"{first}'s",
        f"{first} {last[0]}.",
        f"{first[0]}. {last}",
        last,
        f"{first} {last}'s",
        first.lower(),
        first.upper(),
        f"{last}, {first}",
    ]
    return rng.sample(spellings, count)


_BUILDERS: dict[str, Callable[[Random, str], Built]] = {
    "same_first_name": _same_first_name,
    "same_name_other_role": _same_name_other_role,
    "family_member": _family_member,
    "nickname": _nickname,
    "possessive": _possessive,
    "inflection": _inflection,
    "abbreviation": _abbreviation,
    "thin_profile_fragment": _thin_profile_fragment,
    "established_same_name": _established_same_name,
    "many_document_fragments": _many_document_fragments,
    "large_closure": _large_closure,
    "endpoint_vs_service": _endpoint_vs_service,
    "numbered_decisions": _numbered_decisions,
    "provider_vs_product": _provider_vs_product,
    "person_vs_group_or_event": _person_vs_group_or_event,
}
