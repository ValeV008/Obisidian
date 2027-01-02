# Testing

```bash
uv sync --locked
uv run --offline pytest
uv run --offline ruff check .
uv run --offline ruff format --check .
```

Unit tests check strict schemas, DOI and PMID provenance rules, line and cue parsing, contextual
fingerprints, the HTTPX/OpenAI request boundary, Europe PMC metadata, timeouts, retry limits, and
invalid responses. Integration tests drive the CLI with temporary databases and vaults and drive
the workflow with fake providers. They check exact provenance, atomic extraction contracts,
duplicates across sources, contradictory findings, transaction rollback and retry, valid wiki
links, review metadata, export idempotency, manual note protection, profile isolation, and symlinks.

Offline extraction recovery tests reopen SQLite after an interruption or provider failure and count
model calls during the retry. They cover empty responses, invalid excerpts, and an interrupted
claim publication after every checkpoint has committed. The two-hour transcript test compares the
complete claim details, including occurrences and evidence, and the generated Markdown between an
uninterrupted run and a resumed run. Migration tests upgrade a populated schema-v2 database and
check preserved assessments, attempts, vault ownership, and byte-identical reprojection.

To smoke test Europe PMC with a public query, run the snippet below after installation. It sends
one provider request. OpenAI live smoke testing requires an authorized API key and a transcript
you are permitted to send to OpenAI. Use the README live workflow for that test.

```bash
uv run python - <<'PY'
from pathlib import Path
import httpx
from knowledge_engine.config import Budget, Settings
from knowledge_engine.models import Mode
from knowledge_engine.providers.europe_pmc import EuropePMC
from knowledge_engine.providers.http import JsonHTTP

settings = Settings(database=Path("unused.db"), vault=Path("unused-vault"),
                    mode=Mode.PRODUCTION, max_requests=1, retries=0)
with httpx.Client(timeout=settings.timeout) as client:
    publications = EuropePMC(JsonHTTP(client, settings, Budget(settings))).search(
        "photosynthesis", 1
    )
    assert publications and publications[0].pmid
    print(publications[0].id)
PY
```
