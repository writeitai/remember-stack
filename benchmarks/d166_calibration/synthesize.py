"""Deterministic synthetic pairs for the D166 §11 failure classes.

Every pair is rendered through the engine's own ``render_state`` and
``profile_summary``, so it has exactly the shape Jev sees for a stored pair.
Names are invented. The label is known by construction (``expected``);
the fixture's ``label`` stays empty until ``merge-labels`` sets it.

Main stratum:

- hard negatives (``different``): ``same_first_name`` (two people who share
  a first name), ``same_name_other_role`` (one full name, a different role and
  relation to the speaker), ``family_member`` (two relatives who share a
  surname, with the relation between them shown as a linking fact);
- hard positives (``same``): ``nickname``, ``possessive``, ``inflection``,
  ``abbreviation`` and ``thin_profile_fragment``.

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

from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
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
    ("same_name_other_role", "main", "different", 25, None),
    ("family_member", "main", "different", 25, None),
    ("nickname", "main", "same", 32, None),
    ("possessive", "main", "same", 32, None),
    ("inflection", "main", "same", 32, None),
    ("abbreviation", "main", "same", 32, None),
    ("thin_profile_fragment", "main", "same", 32, None),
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
            entity_a, entity_b, linking = build(rng, expected)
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
                    "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                    "renderer": IDENTITY_STATE_RENDERER_VERSION,
                    "states": {"ab": state, "ba": _swap_state(state)},
                }
            )
    return records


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
    rng: Random, *, names: list[str], facts: list[str], speaker: str, sessions: int
) -> dict[str, object]:
    """The §7.1 payload of one record, its sources drawn from ``sessions``."""
    facts = facts[:PROFILE_SALIENT_FACT_LIMIT]
    conversation = rng.randint(1, 99)
    sources = []
    for fact in facts[:3]:
        session = rng.randint(1, sessions)
        sources.append(
            {
                "claim": f"{speaker} mentioned: {fact}",
                "document": f"Synthetic conversation {conversation} — session D{session}",
                "date": f"2023-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
            }
        )
    return {
        "names": names,
        "profile": profile_summary(salient_facts=tuple(facts)),
        "facts": facts,
        "sources": sources,
    }


def _pick_person(rng: Random) -> dict[str, str]:
    return _person(rng, first=rng.choice(_FIRST), last=rng.choice(_SURNAME))


Built = tuple[dict[str, object], dict[str, object], list[str]]


# --- main stratum: hard negatives ----------------------------------------------


def _same_first_name(rng: Random, _: str) -> Built:
    one = _pick_person(rng)
    two = _differ(rng, one)
    first = one["first"]
    return (
        _entity(
            rng,
            names=[first],
            facts=_facts(one, subject=first)[: rng.randint(3, 6)],
            speaker=one["speaker"],
            sessions=3,
        ),
        _entity(
            rng,
            names=[first],
            facts=_facts(two, subject=first)[: rng.randint(3, 6)],
            speaker=two["speaker"],
            sessions=3,
        ),
        [],
    )


def _same_name_other_role(rng: Random, _: str) -> Built:
    one = _pick_person(rng)
    two = _differ(rng, one)
    full = f"{one['first']} {one['last']}"
    return (
        _entity(
            rng,
            names=[full, one["first"]],
            facts=_facts(one, subject=full)[:4],
            speaker=one["speaker"],
            sessions=3,
        ),
        _entity(
            rng,
            names=[full],
            facts=_facts(two, subject=full)[:4],
            speaker=two["speaker"],
            sessions=3,
        ),
        [],
    )


def _family_member(rng: Random, _: str) -> Built:
    parent = _pick_person(rng)
    child = _differ(rng, parent)
    child["first"] = rng.choice([name for name in _FIRST if name != parent["first"]])
    title = rng.choice(("Mr.", "Mrs."))
    elder = f"{title} {parent['last']}"
    younger = f"{child['first']} {parent['last']}"
    kin = "father" if title == "Mr." else "mother"
    link = f"{elder} is the {kin} of {younger}."
    return (
        _entity(
            rng,
            names=[elder, f"{child['first']}'s {kin}"],
            facts=[*_facts(parent, subject=elder)[:3], link],
            speaker=parent["speaker"],
            sessions=3,
        ),
        _entity(
            rng,
            names=[younger, child["first"]],
            facts=_facts(child, subject=younger)[:4],
            speaker=child["speaker"],
            sessions=3,
        ),
        [link] if rng.random() < 0.7 else [],
    )


# --- main stratum: hard positives ----------------------------------------------


def _nickname(rng: Random, _: str) -> Built:
    full, short = rng.choice(_NICKNAMES)
    person = _person(rng, first=full, last=rng.choice(_SURNAME))
    facts = _facts(person, subject=full)
    return (
        _entity(
            rng,
            names=[f"{full} {person['last']}", full],
            facts=facts[:6],
            speaker=person["speaker"],
            sessions=3,
        ),
        _entity(
            rng,
            names=[short],
            facts=[fact.replace(full, short) for fact in rng.sample(facts[:6], 2)],
            speaker=person["speaker"],
            sessions=3,
        ),
        [],
    )


def _possessive(rng: Random, _: str) -> Built:
    person = _pick_person(rng)
    first = person["first"]
    facts = _facts(person, subject=first)
    return (
        _entity(
            rng, names=[first], facts=facts[:6], speaker=person["speaker"], sessions=3
        ),
        _entity(
            rng,
            names=[f"{first}'s"],
            facts=[facts[4]],
            speaker=person["speaker"],
            sessions=3,
        ),
        [],
    )


def _inflection(rng: Random, _: str) -> Built:
    group = rng.choice(_GROUPS)
    head, noun = group.rsplit(" ", 1)
    plural = f"{head} {_PLURAL[noun]}"
    speaker = rng.choice(_SPEAKERS)
    city = rng.choice(_CITIES)
    day = rng.choice(_WEEKDAYS)
    facts = [
        f"The {group} meets every {day} at the {city} community centre.",
        f"{speaker} joined the {group} in {rng.randint(2019, 2023)}.",
        f"The {group} is taught by {rng.choice(_FIRST)}.",
        f"{speaker} made new friends at the {group}.",
    ]
    return (
        _entity(rng, names=[group], facts=facts, speaker=speaker, sessions=3),
        _entity(
            rng,
            names=[plural, f"the {plural}"],
            facts=[f"{speaker} goes to {plural} every {day} in {city}."],
            speaker=speaker,
            sessions=3,
        ),
        [],
    )


def _abbreviation(rng: Random, _: str) -> Built:
    words = rng.choice(_ORG_WORDS)
    full = " ".join(words)
    short = "".join(word[0] for part in words for word in part.split())
    speaker = rng.choice(_SPEAKERS)
    city = rng.choice(_CITIES)
    facts = [
        f"{full} is located in {city}.",
        f"{speaker} volunteers at {full} on weekends.",
        f"{full} held a fundraiser in {rng.randint(2019, 2023)}.",
    ]
    return (
        _entity(rng, names=[full], facts=facts, speaker=speaker, sessions=3),
        _entity(
            rng,
            names=[short, f"the {short}"],
            facts=[f"{speaker} volunteers at {short} in {city}."],
            speaker=speaker,
            sessions=3,
        ),
        [],
    )


def _thin_profile_fragment(rng: Random, _: str) -> Built:
    person = _pick_person(rng)
    full = f"{person['first']} {person['last']}"
    facts = _facts(person, subject=full)
    fragment_name = rng.choice((full, person["first"]))
    return (
        _entity(rng, names=[full], facts=facts, speaker=person["speaker"], sessions=3),
        _entity(
            rng,
            names=[fragment_name],
            facts=[rng.choice(facts[:5]).replace(full, fragment_name)],
            speaker=person["speaker"],
            sessions=3,
        ),
        [],
    )


# --- guarded stratum -------------------------------------------------------------


def _established_same_name(rng: Random, expected: str) -> Built:
    return _guarded(rng, expected, counts=((5, 8), (5, 8)), aliases=(1, 3), sessions=24)


def _many_document_fragments(rng: Random, expected: str) -> Built:
    return _guarded(rng, expected, counts=((2, 4), (4, 8)), aliases=(1, 3), sessions=24)


def _large_closure(rng: Random, expected: str) -> Built:
    return _guarded(rng, expected, counts=((2, 8), (2, 8)), aliases=(5, 10), sessions=3)


def _guarded(
    rng: Random,
    expected: str,
    *,
    counts: tuple[tuple[int, int], tuple[int, int]],
    aliases: tuple[int, int],
    sessions: int,
) -> Built:
    """Two namesake records; one person (``same``) or two (``different``)."""
    one = _pick_person(rng)
    first = one["first"]
    if expected == "same":
        two = one
    else:
        two = _differ(rng, one)
        for key in ("hobby", "city", "speaker"):
            if rng.random() < 0.4:  # namesakes can share evidence
                two[key] = one[key]
    pool_a = _guarded_facts(one, subject=first)
    pool_b = _guarded_facts(two, subject=first)
    size_a, size_b = (rng.randint(*bounds) for bounds in counts)
    if expected == "same":
        overlap = rng.randint(
            max(0, size_a + size_b - len(pool_a)), min(size_a, size_b)
        )
        order = rng.sample(range(len(pool_a)), len(pool_a))
        picked_a = order[:size_a]
        picked_b = order[:overlap] + order[size_a : size_a + size_b - overlap]
    else:
        picked_a = rng.sample(range(len(pool_a)), size_a)
        picked_b = rng.sample(range(len(pool_b)), size_b)
    return (
        _entity(
            rng,
            names=_aliases(rng, one, count=rng.randint(*aliases)),
            facts=[pool_a[index] for index in sorted(picked_a)],
            speaker=one["speaker"],
            sessions=sessions,
        ),
        _entity(
            rng,
            names=_aliases(rng, two, count=rng.randint(*aliases)),
            facts=[pool_b[index] for index in sorted(picked_b)],
            speaker=two["speaker"],
            sessions=sessions,
        ),
        [],
    )


def _guarded_facts(person: dict[str, str], *, subject: str) -> list[str]:
    """Ten facts, most salient first: the eight of ``_facts`` and two more."""
    return [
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
}
