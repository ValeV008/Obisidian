# Data model

SQLite schema version 5 uses foreign keys, explicit unique keys, and JSON payloads for validated
domain contracts. See `store.py` for the schema and `models.py` for payload definitions.

| Entity or relation | Key and contents |
| --- | --- |
| `profile` | Singleton with immutable mode and a UUID that binds a vault to the database |
| `sources` | Stable local identity or canonical podcast episode identity; raw UTF-8 transcript, URL, publication date, transcript origin and speaker disclosures |
| `segments` | Source and ordinal; contextual analysis window and cue map to literal transcript offsets, timestamps, speaker labels, and ownership |
| `extraction_checkpoints` | Source and segment ordinal, input identity, validated extraction payload (including empty results), completion time, and reasoner/prompt identity |
| `claims` | Stable digest of normalized statement, empirical status, population, conditions, intervention, dosage and outcome |
| `occurrences` | Claim, source and segment association; literal original statement, excerpt, classification and extraction context |
| `concepts` and `claim_concepts` | Topic, problem and proposed solution nodes and their many-to-many claim edges |
| `publications` | Deduplicated primary identity; `pmid-…` for MED records or `synthetic-…` for fixtures |
| `research_runs` | Compatibility projection for the initial round per claim |
| `research_rounds`, `research_round_queries`, `research_round_hits` | Ordered immutable round identity, exact query, completion marker, rank, and frozen publication snapshots |
| `research_query_checkpoints` | Completed query snapshots, including zero-result searches, for retry without repeated provider calls |
| `appraisal_checkpoints`, `research_round_appraisals` | Durable publication appraisal results keyed to their claim or research round |
| `evaluations` | Claim and assessment version linked to its research round; verdict, certainty, decision-policy version and assessment date |
| `evidence` | Evaluation and publication association with frozen metadata and appraisal or recorded exclusion |
| `review_tasks` | Claim and assessment version; open human-review task. Resolution workflow is planned. |
| `jobs` and `attempts` | Stage and item key; current durable state and append-only attempt outcomes |
| `provider_usage` | Invocation timestamp, HTTP request attempts, reserved output tokens, and output tokens reported by OpenAI |

Topics and problems normalize whitespace and case. Claim keys preserve case and punctuation as
well as scope. Proposed solutions are scoped to a claim so that interventions with different
populations or doses retain distinct references. A repeated claim adds an occurrence and any
derived concept links. A claim with the same normalized wording and different context remains
separate and receives a related-claim link. Approximate paraphrase matching is deferred.

Problem–solution links are derived from claims joining both concepts. Publication links come from
the claim’s evaluation snapshots, with directional references on claim and review notes and
backlinks on publication notes. The vault contains one evidence note per publication identity.
When records vary across searches, the review preserves the specific snapshot used for its
evaluation. Export paths use stable IDs and never depend on untrusted labels.

Migration 002 added extraction checkpoints, migration 003 added input identities and research/appraisal
checkpoints, migration 004 added ordered research rounds, and migration 005 added provider usage.
Each migration runs in the same
transaction that updates the schema version.
Version 1 extraction jobs remain authoritative for legacy sources. Completed jobs already contain
published claims, even when individual segments yielded none. Previously failed or pending jobs
have no durable per-segment results and populate checkpoints on their next run. Checkpoint payloads
remain in SQLite after publication for extraction provenance.
