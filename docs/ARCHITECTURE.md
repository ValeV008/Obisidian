# Architecture

The CLI composes an application workflow with replaceable adapters. SQLite commits stage outputs
with their job state, and the vault is a derived projection of SQLite.

```mermaid
flowchart TD
    CLI[Typer CLI] --> Ingest[Transcript ingestion]
    Ingest --> DB[(SQLite)]
    CLI --> Workflow[Deterministic workflow]
    Workflow --> Reasoner[Reasoner contract]
    Workflow --> Literature[Literature contract]
    Workflow --> DB
    DB --> Vault[Safe note projection]
    Vault --> Obsidian[Obsidian Markdown vault]
```

| Module | Responsibility and extension point |
| --- | --- |
| `ingestion.py` | `Ingestor.read` returns a source and contextual windows with cue-to-source maps. Local text, Markdown, SRT and WebVTT plus RSS episode metadata and published transcript links. |
| `models.py` | Pydantic contracts for sources, LLM responses, publications, and versioned verdicts. |
| `providers/interfaces.py` | `Reasoner.generate` returns a typed contract. `Literature.search` returns publications and declares its profile. `Embeddings` and `ClaimSimilarity` are future seams. |
| `providers/openai.py` | Responses API structured outputs with separate instructions and JSON data, no tools, and response validation. |
| `providers/europe_pmc.py` | Europe PMC MED search, validated primary identifiers and metadata, abstract extraction. |
| `providers/http.py` | Timeouts, rate pacing per CLI process, bounded JSON responses, transient retries, shared budgets and invocation usage counts. |
| `prompts.py` | Versioned domain instructions for extraction, search planning, and abstract appraisal. |
| `workflow.py` | Stage ordering, grounding checks, exact identity, evidence handling, and deterministic verdicts. |
| `store.py` | Schema migration and profile binding, input-versioned extraction checkpoints, query/appraisal checkpoints, immutable research rounds, failure history and provenance queries. |
| `vault.py` | Graph projection, wiki links, note ownership and edit checks, safe local file writes. |
| `cli.py` | Operator commands, exit codes, provider selection, and configuration wiring. |

## Stage boundaries

| Stage | Input | Committed output |
| --- | --- | --- |
| Ingest | Local path, RSS episode and metadata | Canonical source, transcript cue maps and extraction job, or metadata-only source when transcript is unavailable |
| Extract | Source segments | Validated responses checkpointed per segment, then claims, occurrences, concept associations and research jobs committed together |
| Research | Canonical claim and scope | Round-scoped question, ordered queries, frozen ranked publication snapshots and evaluation job |
| Evaluate | Research round and publication snapshots | Checkpointed appraisals and exclusions, versioned assessment linked to its round, review task |
| Sync | Consistent SQLite snapshot | Owned Markdown notes with wiki links |

Research jobs for nonempirical claims record the bypass and enqueue evaluation. The evaluation
stage assigns the corresponding nonempirical verdict. The status of a stage is pending, failed, or
complete. Extraction validates and commits each segment independently, including empty responses.
On retry it selects segments without checkpoints. Once all are present, it publishes the saved
responses in ordinal order and marks the source complete in one transaction. If publishing fails,
all checkpoints remain available for retry. A failed attempt records a sanitized error and
implementation identity. Failures before ingestion and export file conflicts are reported
directly through the CLI.

The single-user MVP serializes writes per database with SQLite transactions. Extraction checks
for an existing checkpoint again under the write lock before making the provider call. Overlapping
writers can time out while a request holds that lock. WAL permits concurrent reads once the
database is open. Interruption before a checkpoint commits can repeat that request. Search queries
and publication appraisals commit independently, so retry resumes at the first missing checkpoint.
Sync
serializes its database snapshot with writers and can recover from a partial export on the next
run. Ownership metadata and a body hash protect manual
or edited files. The vault writer checks descendant symlinks and uses same-directory temporary
files with atomic creation or replacement on filesystems supporting hard links and atomic rename.
Generated filenames use shortened titles with numeric suffixes for collisions. Sync uses the
original ID in frontmatter to keep assigned names stable. It retires old hashed filenames after
writing the new notes and links without conflicts and rechecking ownership.
A manual edit racing an existing-note replacement falls outside the ownership check. Avoid
editing generated files while syncing.

Production and demo have independent databases and vault bindings. The database profile cannot
change after creation. Before storing a publication, the workflow checks whether its identifier
matches that profile. The demo provider sends zero network requests.

## Research refresh

`knowledge review --refresh CLAIM_ID` creates a pending round with frozen claim inputs and ordered
queries, then resumes incomplete searches and appraisals when retried. A new evaluation and evidence
snapshot commit together only after the required stages finish. Earlier assessments retain their
run IDs and snapshots. Age and provider retraction flags appear as review reasons.

Live invocations record request attempts, reserved output tokens, and output tokens reported by the
OpenAI Responses API. Literature request counts include retry attempts. Reported token fields remain
zero when a provider does not return usage data.
