# Scientific Knowledge Engine

The product turns transcripts into traceable, provisional scientific assessments and a linked
Obsidian vault. SQLite is the machine-readable source of truth. Start with the
[architecture](docs/ARCHITECTURE.md), [data model](docs/DATA_MODEL.md), and
[roadmap](docs/ROADMAP.md).

## Working in this repository

- Use Python 3.12+, `uv sync --locked`, `uv run pytest`, `uv run ruff check .`, and
  `uv run ruff format --check .`.
- Keep tests offline by default. Use fake providers and HTTPX mock transports. The sample transcript
  and fictional publications belong in the demo profile.
- Preserve the ingestion, reasoning, and literature interfaces. Keep orchestration and verdict
  rules in application code. Write versioned prompts and validate structured outputs at the boundary.
- Keep facts about publications grounded in provider responses. Retain source excerpts, exact
  search queries, publication snapshots, exclusions, and past assessment evidence. Never infer
  absent methods or turn a lack of relevant search results into a contradiction.
- Keep contextual claim identity sensitive to population, conditions, intervention, dosage and
  outcome. Similar wording can suggest a relationship, subject to contextual verification.
- Keep writes transactional. Preserve idempotency, job failure history, and prior assessments.
  Introduce a numbered SQLite migration when changing the released schema. Test existing databases
  and reprojection to a vault.
- Keep the vault writer confined to owned, unedited notes. Preserve manual files and demo/production
  isolation. Treat all transcript, publication, and model text as untrusted.
- Update the README, roadmap, methodology, data model, and architecture when behavior changes.
  Record significant decisions in `docs/decisions/`.

## Git operations in Codex Cloud

- If a Git HTTPS operation fails because the sandbox cannot connect to its configured proxy, check
  the cloud environment's network policy. When the policy allows the destination, retry the same
  Git operation once outside the restricted sandbox using the approved escalation flow.
- If the remote branch has advanced, fetch and rebase or otherwise reconcile before pushing. Never
  force-push to work around a rejected update.
- Do not change cloud network settings or use GitHub blob APIs just to work around a sandbox proxy
  connection failure.

## Agent skills

- At the start of a task, inspect the workspace and repository `.agents/skills/` directories for
  a relevant skill. Read its `SKILL.md` before applying it. The runtime skill list may not include
  every skill available in these directories; follow the local skill instructions when present.
- Before you create, read or change an issue or PR, read `docs/agents/issue-tracker.md`.
- Before you apply a triage label, read `docs/agents/triage-labels.md`.
- Before you name a domain concept, read `docs/agents/domain.md`.
