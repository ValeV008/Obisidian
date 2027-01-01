# Scientific Knowledge Engine

Turn a local transcript into a searchable Obsidian vault of scientific claims, research queries,
publication records, and assessment history. The SQLite database retains the original transcript,
source provenance, processing state, and evidence snapshots.

## Install

Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/), then run these commands from the
project root.

```bash
uv sync --locked
uv run knowledge --help
```

## Run the offline demonstration

```bash
uv run knowledge --demo process examples/synthetic-transcript.txt
uv run knowledge --demo claims list
uv run knowledge --demo status
```

Open `DemoKnowledgeVault` as a vault in Obsidian, then open `Indexes/Knowledge.md`. The demonstration
uses scripted providers and two clearly labeled fictional research records. It shows an inconclusive
assessment with both directions of evidence and a personal opinion that bypasses research. Rerunning
the same command should report zero updated notes. After installation, add `--offline` after
`uv run` to prevent dependency downloads as well.

## Process a real transcript

Set `OPENAI_API_KEY` in your environment or create a local `.env` from `.env.example`. With a
`.env` file, pass `--env-file .env` to `uv run`.

```bash
uv run --env-file .env knowledge init
uv run --env-file .env knowledge process ./my-transcript.txt
uv run knowledge claims list
uv run knowledge claims show CLAIM_ID
uv run knowledge status
uv run knowledge review --outdated --days 180
```

Open `KnowledgeVault/Indexes/Knowledge.md` in Obsidian. Live processing sends transcript segments
and abstracts to OpenAI and search terms to Europe PMC. The OpenAI request sets `store: false`.
Use the offline demo for a workflow with no provider calls.

Both `ingest` and `process` accept `--title`, `--author`, `--url`, and `--published YYYY-MM-DD`.
UTF-8 `.txt`, `.md`, and `.srt` are supported. In line-based transcripts, a prefix like
`[00:03:12] Alex: ...` supplies timestamp and speaker. SRT cues supply start and end timestamps and
can include a speaker prefix. These formats preserve supplied timing and attribution. They require
no audio transcription or speaker inference.

### Run or retry individual stages

```bash
uv run knowledge ingest ./my-transcript.txt
uv run --env-file .env knowledge extract --pending
uv run --env-file .env knowledge research --pending
uv run --env-file .env knowledge evaluate --pending
uv run knowledge sync
```

`status` shows pending, failed, and complete stages and recent failures. Fix a temporary provider
error or increase a limit and repeat the failed stage or the original `process` command. Completed
extraction segments are reused, including segments that returned no claims. Claims and research
jobs become available once all segments for the source have completed. A request interrupted
before its result is saved can be repeated. Research and evaluation roll back the whole stage on
failure and can repeat provider calls. Batch commands continue processing other items when one
fails and return a nonzero exit status if failures occurred.

Existing SQLite databases upgrade automatically to schema version 2 on open. Sources marked
complete in version 1 remain complete. Previously failed or pending extractions start at the
first segment because version 1 saved extraction results only after the whole source succeeded.

## Configuration

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | Required for live LLM requests | OpenAI credential |
| `KNOWLEDGE_DB` | `.knowledge/engine.sqlite3` | Production database |
| `KNOWLEDGE_VAULT` | `KnowledgeVault` | Production vault |
| `KNOWLEDGE_DEMO_DB` | `.knowledge/demo.sqlite3` | Demo database |
| `KNOWLEDGE_DEMO_VAULT` | `DemoKnowledgeVault` | Demo vault |
| `KNOWLEDGE_OPENAI_MODEL` | `gpt-4.1-mini` | OpenAI model with Responses structured output support |
| `KNOWLEDGE_MAX_SOURCE_BYTES` | `250000` | Input file size ceiling |
| `KNOWLEDGE_MAX_REQUESTS` | `150` | Shared provider request ceiling per invocation, including retries |
| `KNOWLEDGE_MAX_OUTPUT_TOKENS` | `180000` | Sum of reserved OpenAI output tokens per invocation |
| `KNOWLEDGE_RESPONSE_TOKENS` | `2500` | OpenAI output token ceiling per attempt |
| `KNOWLEDGE_MAX_INPUT_BYTES` | `64000` | Serialized OpenAI request byte ceiling |
| `KNOWLEDGE_RESULTS_PER_QUERY` | `5` | Europe PMC result ceiling per query |
| `KNOWLEDGE_MAX_APPRAISALS` | `10` | Abstract appraisal ceiling per claim |
| `KNOWLEDGE_TIMEOUT` | `25` | HTTPX timeout in seconds per network operation |
| `KNOWLEDGE_RETRIES` | `2` | Additional attempts on transient failures |

Global options go before the command, for example
`uv run knowledge --db ./research.sqlite3 --vault ./MyVault sync`. The vault contains a
`.knowledge-engine.json` ownership marker tied to the database. Back up these together and keep
manual notes in the same vault under their own names. The exporter reports a conflict when it
encounters a manual or edited generated note, preserves that file, and continues exporting other
notes.

Generated notes use short titles in Obsidian's graph and keep the full titles inside each note.
To refresh a vault created with hashed filenames, run `uv run --offline knowledge sync` or
`uv run --offline knowledge --demo sync` for the demo. Sync moves unedited generated notes to the
readable paths and refreshes generated links. Update any links you wrote by hand that target the
old filenames.

The MVP uses exact contextual claim keys and bounded, abstract-only searches. Conclusions are
provisional research summaries. Every assessment is queued for human review, including health
claims. Review commands list tasks and filter by age. Automated reruns, review resolution, audio,
full-text retrieval, and semantic deduplication are future work.

## Development

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

- [Product requirements](docs/PRD.md)
- [Architecture and provider interfaces](docs/ARCHITECTURE.md)
- [Persistence and knowledge graph](docs/DATA_MODEL.md)
- [Evidence methodology](docs/EVIDENCE_METHODOLOGY.md)
- [Testing and provider smoke checks](docs/TESTING.md)
- [Roadmap](docs/ROADMAP.md)
- [Architecture decisions](docs/decisions/)
