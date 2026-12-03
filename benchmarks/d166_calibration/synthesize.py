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

Guarded stratum (both records span more documents than ``hub_document_cap``):
``established_same_name`` (two established records sharing a name, built as
two different people or as one person's two halves) and
``many_document_fragments`` (one person whose facts were split by document
into two records under compatible names).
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

# (class, stratum, expected label, count): the plan's minimums are ≥ 150 `same`
# and ≥ 100 hard `different` in the main stratum, ≥ 130 `same` and ≥ 60 hard
# `different` in the guarded one, oversampled because real pairs may be few.
_PLAN: tuple[tuple[str, str, str, int], ...] = (
    ("same_first_name", "main", "different", 25),
    ("same_name_other_role", "main", "different", 25),
    ("family_member", "main", "different", 25),
    ("nickname", "main", "same", 32),
    ("possessive", "main", "same", 32),
    ("inflection", "main", "same", 32),
    ("abbreviation", "main", "same", 32),
    ("thin_profile_fragment", "main", "same", 32),
    ("established_same_name", "guarded", "different", 70),
    ("established_same_name", "guarded", "same", 50),
    ("many_document_fragments", "guarded", "same", 90),
)


def synthesize() -> list[dict[str, Any]]:
    """Every synthetic pair of the plan, in a fixed order."""
    records: list[dict[str, Any]] = []
    for name, stratum, expected, count in _PLAN:
        build = _BUILDERS[name]
        for index in range(count):
            rng = Random(f"d166-calibration:{name}:{expected}:{index}")
            entity_a, entity_b, linking = build(rng, expected)
            if rng.random() < 0.5:  # neither side is always the fuller record
                entity_a, entity_b = entity_b, entity_a
            state = render_state(entity_a=entity_a, entity_b=entity_b, linking=linking)
            guarded = stratum == "guarded"
            records.append(
                {
                    "pair_id": f"synthetic:{name}:{expected}:{index:03d}",
                    "source": {"kind": "synthetic", "class": name},
                    "stratum": stratum,
                    "guard": "hub" if guarded else None,
                    "nominated_by": [],
                    "similarity_band": f"synthetic:{name}",
                    "closure_members": [rng.randint(1, 4), rng.randint(1, 4)]
                    if guarded
                    else [1, 1],
                    "closure_documents": [rng.randint(5, 24), rng.randint(5, 24)]
                    if guarded
                    else [rng.randint(1, 3), rng.randint(1, 2)],
                    "expected": expected,
                    "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                    "renderer": IDENTITY_STATE_RENDERER_VERSION,
                    "states": {"ab": state, "ba": _swap_state(state)},
                }
            )
    return records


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
    one = _pick_person(rng)
    first = one["first"]
    if expected == "different":
        two = _differ(rng, one)
        facts_a = _facts(one, subject=first)
        facts_b = _facts(two, subject=first)
    else:
        two = one
        facts = _facts(one, subject=first)
        facts_a = facts[:6]
        facts_b = [*facts[:2], *facts[5:]]
    return (
        _entity(
            rng,
            names=[first, f"{first} {one['last']}"],
            facts=facts_a,
            speaker=one["speaker"],
            sessions=24,
        ),
        _entity(
            rng,
            names=[first, f"{first} {two['last']}"],
            facts=facts_b,
            speaker=two["speaker"],
            sessions=24,
        ),
        [],
    )


def _many_document_fragments(rng: Random, _: str) -> Built:
    person = _pick_person(rng)
    first = person["first"]
    full = f"{first} {person['last']}"
    facts = _facts(person, subject=first)
    cut = rng.randint(3, 5)
    return (
        _entity(
            rng,
            names=[full, first],
            facts=facts[:cut],
            speaker=person["speaker"],
            sessions=12,
        ),
        _entity(
            rng,
            names=[first, f"{first}'s"],
            facts=facts[cut:] + facts[:1],
            speaker=person["speaker"],
            sessions=24,
        ),
        [],
    )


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
}
