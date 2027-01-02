# Product requirements

## Goal

Give an individual researcher a local knowledge base that connects what a source claims with what
the available literature reports, including opposing findings, scope, and uncertainty. Obsidian is
the reading and navigation interface. SQLite is the durable source of truth.

## Phase 1 scope

- Import local UTF-8 text, Markdown, SRT and WebVTT transcripts plus RSS podcast episodes with a
  published or supplied transcript. Preserve the raw transcript and cue offsets, timestamps, speaker
  labels, and available source metadata.
- Extract atomic, classified claim candidates with literal source excerpts. Keep opinions and
  experiences outside empirical verification. Deduplicate only exact contextual fingerprints.
- Generate research questions and three complementary searches for empirical claims. Retrieve
  Europe PMC MED publication metadata and abstracts, validate identifiers, and appraise deduplicated
  results. Preserve evidence in either direction and explain exclusions.
- Assign a scope-aware provisional verdict and separate certainty, persist the evidence snapshot,
  and open a review task. Capture all scientific conclusions as human-review items.
- Export linked Markdown notes with stable paths and ownership checks. Keep a separate user-owned
  annotation note for each source and use the source note as its episode reading view.
- Keep durable extraction, query, and appraisal checkpoints. Preserve immutable research rounds so
  one-claim refreshes can resume without changing the prior assessment.

## Acceptance checks

A fresh installation can run the demo end to end using the README commands. The demo has two
classes of claims, two opposing fictional findings, a complete source-to-review link graph, and
byte-identical notes on repeat processing. Live mode has a real literature adapter and handles
absent OpenAI credentials without losing the source or its queued job. Mocked tests cover live
provider validation and failures, scientific guardrails, and safe vault writes.

## Later milestones

Support richer ingestion and transcription, stronger evidence appraisal and retrieval, semantic
candidate matching, scheduled reassessment, and a research assistant interface. See the [roadmap](ROADMAP.md).
