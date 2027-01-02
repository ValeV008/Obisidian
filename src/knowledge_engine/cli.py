"""Typer commands for local, explicit pipeline execution."""

import json
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

import httpx
import typer
from pydantic import ValidationError

from .config import Budget, EngineError, Settings
from .ingestion import LocalTranscripts, PodcastRSS
from .models import Evaluation, Mode, Source, SpeakerDisclosure, digest, now
from .providers.demo import DemoLiterature, DemoReasoner
from .providers.europe_pmc import EuropePMC
from .providers.http import JsonHTTP
from .providers.openai import OpenAI
from .store import Store
from .vault import Vault
from .workflow import Workflow

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)
claims = typer.Typer(no_args_is_help=True)
app.add_typer(claims, name="claims")


@app.callback()
def configure(
    ctx: typer.Context,
    demo: Annotated[bool, typer.Option(help="Use isolated synthetic fixtures.")] = False,
    db: Annotated[Path | None, typer.Option(help="SQLite path.")] = None,
    vault: Annotated[Path | None, typer.Option(help="Local Obsidian vault path.")] = None,
) -> None:
    try:
        ctx.obj = Settings.load(Mode.DEMO if demo else Mode.PRODUCTION, db, vault)
    except ValidationError as exc:
        fields = ", ".join(str(entry["loc"][0]) for entry in exc.errors())
        typer.echo(f"Invalid configuration fields: {fields}", err=True)
        raise typer.Exit(1) from None


@contextmanager
def session(ctx: typer.Context) -> Iterator[tuple[Settings, Store]]:
    settings: Settings = ctx.obj
    try:
        store = Store(settings.database, settings.mode)
        try:
            yield settings, store
        finally:
            store.close()
    except (EngineError, OSError, sqlite3.Error) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    except (ValueError, ValidationError):
        typer.echo("Error: invalid transcript, date, metadata or stored data.", err=True)
        raise typer.Exit(1) from None


@contextmanager
def pipeline(settings: Settings, store: Store) -> Iterator[Workflow]:
    if settings.mode == Mode.DEMO:
        yield Workflow(store, DemoReasoner(), DemoLiterature(), settings)
        return
    with httpx.Client(timeout=settings.timeout, follow_redirects=False) as client:
        budget = Budget(settings)
        http = JsonHTTP(client, settings, budget)
        try:
            yield Workflow(store, OpenAI(http, settings), EuropePMC(http), settings)
        finally:
            store.record_provider_usage(
                budget.requests_used,
                budget.reserved_output_tokens,
                budget.reported_output_tokens,
            )


def _ingest(
    settings: Settings,
    store: Store,
    path: Path,
    title: str | None,
    author: str | None,
    url: str | None,
    published: str | None,
) -> str:
    source, segments = LocalTranscripts(settings.max_source_bytes).read(
        path,
        title=title,
        author=author,
        url=url,
        published=date.fromisoformat(published) if published else None,
    )
    store.ingest(source, segments)
    return source.id


def _sync(settings: Settings, store: Store) -> None:
    updated, conflicts = Vault(settings.vault, store).sync()
    typer.echo(f"Updated {updated} generated notes in {settings.vault}.")
    if conflicts:
        raise EngineError("\n".join(conflicts))


def emit(data: object) -> None:
    typer.echo(json.dumps(data, indent=2))


@app.command()
def init(ctx: typer.Context) -> None:
    """Initialize a local database and bind a vault to it."""
    with session(ctx) as (settings, store):
        Vault(settings.vault, store).initialize()
        typer.echo(f"Initialized {settings.mode.value} database and vault.")


@app.command()
def ingest(
    ctx: typer.Context,
    path: Path,
    title: str | None = None,
    author: str | None = None,
    url: str | None = None,
    published: str | None = None,
) -> None:
    """Store a transcript and enqueue claim extraction."""
    with session(ctx) as (settings, store):
        typer.echo(_ingest(settings, store, path, title, author, url, published))


@app.command("podcast-import")
def podcast_import(
    ctx: typer.Context,
    feed_url: str,
    episode_url: Annotated[
        str | None, typer.Option(help="Episode link or GUID in the feed.")
    ] = None,
    transcript: Annotated[Path | None, typer.Option(help="Use a local transcript file.")] = None,
    speaker: Annotated[
        str | None, typer.Option(help="Speaker named in a documented disclosure.")
    ] = None,
    speaker_disclosure: Annotated[
        str | None, typer.Option(help="Documented speaker disclosure text.")
    ] = None,
    disclosure_timestamp: Annotated[
        str | None, typer.Option(help="Timestamp for the disclosure.")
    ] = None,
) -> None:
    """Import an RSS episode and its published or supplied transcript."""
    with session(ctx) as (settings, store):
        try:
            with httpx.Client(timeout=settings.timeout, follow_redirects=False) as client:
                adapter = PodcastRSS(client, settings.max_source_bytes)
                episode = adapter.episode(feed_url, episode_url)
                if transcript is not None:
                    source, segments = LocalTranscripts(settings.max_source_bytes).read(
                        transcript,
                        title=episode.title,
                        author=episode.author,
                        url=episode.url,
                        published=episode.published,
                        canonical_id=episode.canonical_id,
                        locator=episode.url,
                        transcript_origin=transcript.resolve().as_uri(),
                    )
                elif episode.transcript_url:
                    payload, suffix = adapter.fetch_transcript(episode)
                    with tempfile.TemporaryDirectory(prefix="knowledge-podcast-") as temporary:
                        path = Path(temporary) / f"transcript{suffix}"
                        path.write_bytes(payload)
                        source, segments = LocalTranscripts(settings.max_source_bytes).read(
                            path,
                            title=episode.title,
                            author=episode.author,
                            url=episode.url,
                            published=episode.published,
                            canonical_id=episode.canonical_id,
                            locator=episode.url,
                            transcript_origin=episode.transcript_url,
                        )
                else:
                    source = Source(
                        id=digest(episode.canonical_id)[:32],
                        locator=episode.url,
                        title=episode.title,
                        canonical_id=episode.canonical_id,
                        url=episode.url,
                        author=episode.author,
                        published=episode.published,
                        transcript_origin=None,
                        transcript="",
                        ingested_at=now(),
                    )
                    segments = []
                if speaker_disclosure:
                    if not speaker:
                        raise ValueError("A speaker name is required with --speaker-disclosure")
                    disclosure = SpeakerDisclosure(
                        speaker=speaker,
                        disclosure=speaker_disclosure,
                        source_url=episode.url,
                        timestamp=disclosure_timestamp,
                    )
                    source = source.model_copy(update={"speaker_disclosures": [disclosure]})
        except (httpx.HTTPError, ValueError) as exc:
            raise typer.BadParameter(f"Podcast import failed: {type(exc).__name__}.") from None
        if segments:
            store.ingest(source, segments)
        else:
            store.ingest_metadata(source)
        _sync(settings, store)
        emit(
            {
                "source_id": source.id,
                "title": source.title,
                "episode_url": source.url,
                "published": source.published.isoformat() if source.published else None,
                "transcript_origin": source.transcript_origin,
                "transcript_attached": bool(source.transcript),
                "next_step": "knowledge extract --pending"
                if source.transcript
                else "Attach a transcript with podcast-import --transcript PATH.",
            }
        )


@app.command()
def process(
    ctx: typer.Context,
    path: Path,
    title: str | None = None,
    author: str | None = None,
    url: str | None = None,
    published: str | None = None,
) -> None:
    """Ingest, extract, research, evaluate and export a transcript."""
    with session(ctx) as (settings, store):
        Vault(settings.vault, store).initialize()
        source_id = _ingest(settings, store, path, title, author, url, published)
        with pipeline(settings, store) as workflow:
            workflow.process(source_id)
        typer.echo(f"Processed source {source_id} ({settings.mode.value}).")
        _sync(settings, store)


@app.command()
def extract(ctx: typer.Context, pending: bool = typer.Option(False, "--pending")) -> None:
    """Extract claims from pending or failed sources."""
    if not pending:
        raise typer.BadParameter("Pass --pending to select the extraction queue.")
    with session(ctx) as (settings, store), pipeline(settings, store) as workflow:
        workflow.run_pending("extract", workflow.extract)


@app.command()
def research(ctx: typer.Context, pending: bool = typer.Option(False, "--pending")) -> None:
    """Research pending or failed claims."""
    if not pending:
        raise typer.BadParameter("Pass --pending to select the research queue.")
    with session(ctx) as (settings, store), pipeline(settings, store) as workflow:
        workflow.run_pending("research", workflow.research)


@app.command()
def evaluate(ctx: typer.Context, pending: bool = typer.Option(False, "--pending")) -> None:
    """Evaluate pending or failed researched claims."""
    if not pending:
        raise typer.BadParameter("Pass --pending to select the evaluation queue.")
    with session(ctx) as (settings, store), pipeline(settings, store) as workflow:
        workflow.run_pending("evaluate", workflow.evaluate)


@app.command()
def sync(ctx: typer.Context) -> None:
    """Export a database snapshot to Obsidian."""
    with session(ctx) as (settings, store):
        _sync(settings, store)


@app.command()
def status(ctx: typer.Context) -> None:
    """Report durable stage state, record counts and failure history."""
    with session(ctx) as (settings, store):
        db = store.db
        emit(
            {
                "profile": settings.mode.value,
                "database": str(settings.database),
                "vault": str(settings.vault),
                "sources": db.execute("SELECT count(*) FROM sources").fetchone()[0],
                "claims": db.execute("SELECT count(*) FROM claims").fetchone()[0],
                "jobs": [
                    dict(row)
                    for row in db.execute(
                        "SELECT stage,state,count(*) AS total FROM jobs GROUP BY stage,state"
                    )
                ],
                "pending_work": {
                    stage: db.execute(
                        "SELECT count(*) FROM jobs WHERE stage=? AND state!='complete'", (stage,)
                    ).fetchone()[0]
                    for stage in ("extract", "research", "evaluate")
                },
                "budget_exhausted_jobs": [
                    dict(row)
                    for row in db.execute(
                        "SELECT stage,item_id,finished_at,error FROM attempts "
                        "WHERE error LIKE '%request limit%' OR error LIKE '%token limit%' "
                        "ORDER BY id DESC"
                    )
                ],
                "search_coverage": {
                    "queries": db.execute("SELECT count(*) FROM research_round_queries").fetchone()[
                        0
                    ],
                    "queries_with_no_results": db.execute(
                        "SELECT count(*) FROM research_round_queries q "
                        "WHERE q.completed_at IS NOT NULL AND NOT EXISTS "
                        "(SELECT 1 FROM research_round_hits h WHERE h.run_id=q.run_id "
                        "AND h.ordinal=q.ordinal)"
                    ).fetchone()[0],
                    "bounded_provider": "Europe PMC configured result limit per query",
                },
                "research_rounds": [
                    dict(row)
                    for row in db.execute(
                        "SELECT claim_id,ordinal,state,provider,searched_at FROM research_rounds "
                        "ORDER BY claim_id,ordinal"
                    )
                ],
                "provider_usage": {
                    "invocations": db.execute("SELECT count(*) FROM provider_usage").fetchone()[0],
                    "request_attempts": db.execute(
                        "SELECT COALESCE(sum(request_attempts),0) FROM provider_usage"
                    ).fetchone()[0],
                    "reserved_output_tokens": db.execute(
                        "SELECT COALESCE(sum(reserved_output_tokens),0) FROM provider_usage"
                    ).fetchone()[0],
                    "reported_output_tokens": db.execute(
                        "SELECT COALESCE(sum(reported_output_tokens),0) FROM provider_usage"
                    ).fetchone()[0],
                    "latest": [
                        dict(row)
                        for row in db.execute(
                            "SELECT recorded_at,request_attempts,reserved_output_tokens,"
                            "reported_output_tokens FROM provider_usage ORDER BY id DESC LIMIT 10"
                        )
                    ],
                },
                "recent_failures": [
                    dict(row)
                    for row in db.execute(
                        "SELECT stage,item_id,finished_at,error FROM attempts "
                        "WHERE error IS NOT NULL ORDER BY id DESC LIMIT 20"
                    )
                ],
            }
        )


@claims.command("list")
def list_claims(ctx: typer.Context) -> None:
    """List claims with the latest verification state."""
    with session(ctx) as (settings, store):
        result = []
        for row in store.db.execute("SELECT id,payload FROM claims ORDER BY id"):
            evaluation = store.latest_evaluation(row["id"])
            result.append(
                {
                    "id": row["id"],
                    "statement": json.loads(row["payload"])["statement"],
                    "status": evaluation.verdict.value if evaluation else "PENDING",
                }
            )
        emit({"profile": settings.mode.value, "claims": result})


@claims.command("show")
def show_claim(ctx: typer.Context, claim_id: str) -> None:
    """Show claim provenance, searches and assessment history."""
    with session(ctx) as (_, store):
        emit(store.claim_detail(claim_id))


@app.command()
def review(
    ctx: typer.Context,
    refresh: Annotated[
        str | None, typer.Option(help="Refresh one claim in a new resumable research round.")
    ] = None,
    outdated: Annotated[
        bool, typer.Option(help="Include only assessments older than --days.")
    ] = False,
    days: Annotated[int, typer.Option(min=0, max=36_500)] = 180,
) -> None:
    """List human-review tasks and optionally filter by assessment age."""
    with session(ctx) as (settings, store):
        if refresh:
            previous = store.latest_evaluation(refresh)
            with pipeline(settings, store) as workflow:
                current = workflow.refresh(refresh)
            _sync(settings, store)
            old_ids = set(previous.assessed_publications) if previous else set()
            new_ids = set(current.assessed_publications)
            emit(
                {
                    "profile": settings.mode.value,
                    "claim_id": refresh,
                    "previous": previous.model_dump(mode="json") if previous else None,
                    "latest": current.model_dump(mode="json"),
                    "changes": {
                        "verdict": [previous.verdict.value, current.verdict.value]
                        if previous and previous.verdict != current.verdict
                        else None,
                        "certainty": [previous.certainty.value, current.certainty.value]
                        if previous and previous.certainty != current.certainty
                        else None,
                        "new_evidence": sorted(new_ids - old_ids),
                        "no_longer_assessed": sorted(old_ids - new_ids),
                    },
                }
            )
            return
        cutoff = now() - timedelta(days=days)
        rows = store.db.execute(
            "SELECT e.payload FROM review_tasks t JOIN evaluations e USING (claim_id,version) "
            "WHERE t.state='open' ORDER BY claim_id,version"
        )
        tasks = [Evaluation.model_validate_json(row["payload"]) for row in rows]
        review_rows = []
        for item in tasks:
            if outdated and item.assessed_at >= cutoff:
                continue
            previous_papers = {
                row["publication_id"]: json.loads(row["publication"])
                for row in store.db.execute(
                    "SELECT publication_id,publication FROM evidence "
                    "WHERE claim_id=? AND version=?",
                    (item.claim_id, item.version),
                )
            }
            latest_round = store.db.execute(
                "SELECT id FROM research_rounds WHERE claim_id=? ORDER BY ordinal DESC LIMIT 1",
                (item.claim_id,),
            ).fetchone()
            current_flags = set()
            if latest_round:
                current_flags = {
                    (
                        f"pmid-{publication['pmid']}"
                        if publication["pmid"]
                        else publication["fixture_id"]
                    )
                    for row in store.db.execute(
                        "SELECT payload FROM research_round_hits WHERE run_id=?",
                        (latest_round["id"],),
                    )
                    if (publication := json.loads(row["payload"]))["retracted"]
                }
            reasons = []
            if item.assessed_at < cutoff:
                reasons.append("assessment age")
            if any(paper["retracted"] for paper in previous_papers.values()):
                reasons.append("retraction-related evidence flag")
            if any(
                publication_id in current_flags and not paper["retracted"]
                for publication_id, paper in previous_papers.items()
            ):
                reasons.append("new provider retraction flag since this assessment")
            review_rows.append(
                {
                    "claim_id": item.claim_id,
                    "version": item.version,
                    "assessed_at": item.assessed_at.isoformat(),
                    "verdict": item.verdict.value,
                    "reasons": reasons,
                }
            )
        emit(
            {
                "profile": settings.mode.value,
                "tasks": review_rows,
            }
        )
