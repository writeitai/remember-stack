# Labelling the D166 calibration pairs

The candidate fixture `candidates.jsonl.gz` holds the pairs the identity
question is calibrated on (design
[§11](../../plan/designs/periodic_identity_convergence_design.md#11-calibration-d22)).
**The checked-in fixture is labelled**: synthetic pairs and real splits by
construction, real
pairs by this procedure on 2026-12-03, cross-checked by GPT-6.2 sol (results
in [benchmarks/d166.md](../d166.md#labels)). Use it as it is for the paid run.
This file is the procedure that set the labels; run it again only to label a
rebuilt fixture's new pairs, and use `merge-labels` only after a rebuild. It must run
before the paid measurement is analysed, and it makes no Jev call.

## What a label means

A label is the ground truth for one question: do the two records refer to the
same real-world referent?

- `same`: one person, organisation, place, product, document, event or
  concept. A nickname, a possessive (`Caroline's`), an inflected form or a
  record that simply knows fewer facts is still `same`.
- `different`: the evidence shows two referents, for example two people who
  share a first name, a person and an event they attend, a book and its
  author, or two relatives.
- `ambiguous`: even with the conversation, a careful reader cannot tell.
  Ambiguous pairs are recorded and excluded from the measurement.

Every `different` label is a hard negative. Each real pair was nominated
because its names or profile vectors look alike, and each synthetic
`different` pair was built to look like the same referent.

## What a labeller sees

Each pair record carries the exact state Jev is asked on, in both entity
orders: `states.ab` (the lower entity id is `entity_a`) and `states.ba` (the
two records exchanged). Give the labeller:

1. both rendered states, with every source title blinded to one neutral
   form, `Conversation <n> — session <k>`, by `fixture.blind`. The blinding is
   for labellers only, so a title cannot tell them which pairs are real; the
   fixture, and so Jev, keeps the engine's exact render, real titles included.
   The Claude labellers saw the original titles; GPT-6.2 sol saw blinded
   packets; and
2. for a real pair (`source.kind == "store"`), the public LoCoMo excerpts it
   needs: every session listed in the record's `source.titles` (the original
   titles, `LoCoMo conv-NN — session DN`, kept outside the states), plus any
   session in which one of the record's `names` occurs. Give the excerpts
   without their conversation id, as the session text only. Read the sessions from the pinned dataset
   (`benchmarks/locomo/dataset.py`, SHA-256
   `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`) for the
   conversation in `source.store`.

The labeller answers `same`, `different` or `ambiguous` with a one-line
rationale that names the deciding evidence.

## Procedure

1. **Synthetic pairs and real splits** (`source.kind` `synthetic` or
   `real_split`) are labelled by construction: their label is the record's
   `expected` field (a real split is two disjoint fragments of one real
   root, so always `same`).
   `merge-labels` sets it and records the labeller id `construction`.
2. **Two blinded labellers** label every real pair. Each is a Claude agent
   on a different model, and neither sees the other's answers or any Jev
   answer. Blinding and model diversity are what the procedure guarantees; it
   does not establish that the two labellers' errors are uncorrelated (models
   from one family may share blind spots), and the agreement rate should be
   read with that in mind. Each writes one JSONL file, one line per pair:

   ```json
   {"pair_id": "conv-26:…:…", "labeller": "<model id>", "label": "same", "rationale": "Both are Caroline, the transgender counsellor; the second record only knows her pottery bowl.", "state_sha256": "<64 hex>"}
   ```

   `state_sha256` is `fixture.labelling_state_sha256` of the canonical `ab`
   state shown to the voter in its packet: the SHA-256 of that state's JSON
   with sorted keys (the fixture's state, or its blinded form for a blinded
   packet). Every field is required.

3. **Agreement sets the label.** When both labellers give the same answer,
   that is the label (two `ambiguous` answers make the pair `ambiguous`).
4. **A disagreement goes to a third adjudicator**, a Claude agent on a model
   different from both labellers, given both states, both labellers' answers
   and rationales and the *full* LoCoMo conversation. It writes the same
   JSONL format. Its answer is the label. Every vote records `state_sha256`,
   the SHA-256 (`fixture.labelling_state_sha256`) of the state shown in its
   packet; `merge-labels` refuses a vote whose state is neither the fixture's
   state nor its blinded form, so a changed state needs fresh votes. It
   also refuses two vote
   files that share a labeller id, and an adjudicator whose id matches either
   labeller of the disputed pair.
5. **Still ambiguous means excluded.** An adjudicator answer of `ambiguous`
   leaves the pair out of the measurement.
6. **A cross-family labeller** (GPT-6.2 sol, a model of another family) labels
   every real pair the same way, blinded to the Claude answers, in the same
   JSONL format with its own labeller id. A real pair's final label is the
   Claude consensus (steps 3–4) only where the cross-family label is the
   same; otherwise the pair is `excluded` and counted. Until the cross-family
   label exists the pair stays unlabelled and the analysis is provisional.
7. **Fold the files into the fixture** and record the agreement:

   ```bash
   uv run python -m benchmarks.d166_calibration merge-labels \
     --labels labeller_a.jsonl labeller_b.jsonl --adjudication adjudicator.jsonl \
     --cross-check cross_family.jsonl
   ```

   This rewrites `candidates.jsonl.gz` with `label` set and every labeller line
   (labeller id, label, rationale) kept in `labels`. It prints the number of
   real pairs both labellers labelled, how many agreed, the agreement share,
   how many disagreements were adjudicated, how many still wait for the
   adjudicator, how many the cross-family labeller confirmed, excluded or has
   not yet labelled, and the label counts per stratum. A pair waiting for
   adjudication keeps `"label": null` and is not measured. Run it again after
   the adjudicator finishes; it always starts from the labeller files. Run it
   again, with the same files, after the fixture is rebuilt with `sample`:
   real pairs keep their labels by `pair_id`, and synthetic pairs take their
   labels from construction again.

Record the labeller and adjudicator model ids and the agreement report in
`benchmarks/d166.md` next to the run.

## Minimums to check after labelling

The design's minimums apply to the labelled pairs, not to the candidates:

- main stratum: at least 150 `same` and at least 100 `different` (of at
  least 300 candidates);
- guarded stratum: at least 130 `same` and at least 60 `different` (of at
  least 200 candidates);
- `guarded_merge_accept` additionally needs at least 50 real (store) pairs
  among the qualifying ones. The ten retained stores supply only 44 guarded
  pairs in total, so this setting stays unset (design §11 item 4) whatever
  the labels say.
