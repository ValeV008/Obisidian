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

## Installed agent skills

- When the user asks to configure this repository for Matt Pocock's workflows, read and follow
  `.agents/skills/setup-matt-pocock-skills/SKILL.md`. If Codex's skill picker or autocomplete does
  not list it, open that file directly; do not rely on a slash command.
- For other tasks that match an installed skill, read its `.agents/skills/<skill-name>/SKILL.md`
  and follow its instructions.
