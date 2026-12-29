"""SQLite persistence for stage transactions and durable extraction checkpoints."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from .config import EngineError
from .models import Evaluation, Extraction, Mode, Segment, Source, now

Stage = Literal["extract", "research", "evaluate"]

SCHEMA_VERSION = 2
SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS profile (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    mode TEXT NOT NULL CHECK (mode IN ('production', 'demo')),
    instance_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS segments (
    source_id TEXT NOT NULL REFERENCES sources(id),
    ordinal INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (source_id, ordinal)
);
CREATE TABLE IF NOT EXISTS claims (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    statement_key TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS claims_statement ON claims(statement_key);
CREATE TABLE IF NOT EXISTS occurrences (
    id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    ordinal INTEGER NOT NULL,
    payload TEXT NOT NULL,
    FOREIGN KEY (source_id, ordinal) REFERENCES segments(source_id, ordinal)
);
CREATE INDEX IF NOT EXISTS occurrences_source ON occurrences(source_id, claim_id);
CREATE INDEX IF NOT EXISTS occurrences_claim ON occurrences(claim_id);
CREATE TABLE IF NOT EXISTS concepts (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('topic', 'problem', 'solution')),
    label TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_concepts (
    claim_id TEXT NOT NULL REFERENCES claims(id),
    concept_id TEXT NOT NULL REFERENCES concepts(id),
    PRIMARY KEY (claim_id, concept_id)
);
CREATE TABLE IF NOT EXISTS publications (id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS research_runs (
    claim_id TEXT PRIMARY KEY REFERENCES claims(id),
    question TEXT,
    provider TEXT NOT NULL,
    reasoner TEXT NOT NULL,
    searched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_queries (
    claim_id TEXT NOT NULL REFERENCES research_runs(claim_id),
    ordinal INTEGER NOT NULL,
    intent TEXT NOT NULL,
    query TEXT NOT NULL,
    PRIMARY KEY (claim_id, ordinal)
);
CREATE TABLE IF NOT EXISTS search_hits (
    claim_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    rank INTEGER NOT NULL,
    publication_id TEXT NOT NULL REFERENCES publications(id),
    payload TEXT NOT NULL,
    PRIMARY KEY (claim_id, ordinal, rank),
    FOREIGN KEY (claim_id, ordinal) REFERENCES research_queries(claim_id, ordinal)
);
CREATE TABLE IF NOT EXISTS evaluations (
    claim_id TEXT NOT NULL REFERENCES claims(id),
    version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    reasoner TEXT NOT NULL,
    PRIMARY KEY (claim_id, version)
);
CREATE TABLE IF NOT EXISTS evidence (
    claim_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    publication_id TEXT NOT NULL REFERENCES publications(id),
    publication TEXT NOT NULL,
    appraisal TEXT,
    exclusion TEXT,
    PRIMARY KEY (claim_id, version, publication_id),
    FOREIGN KEY (claim_id, version) REFERENCES evaluations(claim_id, version),
    CHECK ((appraisal IS NULL) != (exclusion IS NULL))
);
CREATE TABLE IF NOT EXISTS review_tasks (
    claim_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'resolved')),
    PRIMARY KEY (claim_id, version),
    FOREIGN KEY (claim_id, version) REFERENCES evaluations(claim_id, version)
);
CREATE TABLE IF NOT EXISTS jobs (
    stage TEXT NOT NULL CHECK (stage IN ('extract', 'research', 'evaluate')),
    item_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'failed', 'complete')),
    PRIMARY KEY (stage, item_id)
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY,
    stage TEXT NOT NULL,
    item_id TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    error TEXT,
    implementation TEXT NOT NULL,
    FOREIGN KEY (stage, item_id) REFERENCES jobs(stage, item_id)
);
PRAGMA user_version = 1;
"""

MIGRATION_002_EXTRACTION_CHECKPOINTS = """
CREATE TABLE extraction_checkpoints (
    source_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    payload TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    implementation TEXT NOT NULL,
    PRIMARY KEY (source_id, ordinal),
    FOREIGN KEY (source_id, ordinal) REFERENCES segments(source_id, ordinal)
)
"""


class Store:
    def __init__(self, path: Path, mode: Mode):
        self.mode = mode
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            with self.transaction():
                version = self._initialize_schema()
                self.db.execute(
                    "INSERT OR IGNORE INTO profile VALUES (1, ?, ?)", (mode.value, uuid4().hex)
                )
                profile = self.db.execute("SELECT mode,instance_id FROM profile").fetchone()
                self.instance_id = profile["instance_id"]
                if profile["mode"] != mode.value:
                    raise EngineError("Database belongs to the other profile. Use a separate path.")
                if version == 1:
                    self.db.execute(MIGRATION_002_EXTRACTION_CHECKPOINTS)
                    self.db.execute("PRAGMA user_version = 2")
            self.db.execute("PRAGMA journal_mode = WAL")
        except BaseException:
            self.close()
            raise

    def _initialize_schema(self) -> int:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'").fetchone():
                raise EngineError("Database contains an unrecognized schema.")
            # The frozen v1 schema contains only standalone, semicolon-delimited statements.
            # executescript would commit the transaction before creating its tables.
            for statement in SCHEMA_V1.split(";"):
                if statement.strip():
                    self.db.execute(statement)
            return 1
        if version not in {1, SCHEMA_VERSION}:
            raise EngineError(f"Unsupported knowledge engine schema version {version}.")
        return version

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def ingest(self, source: Source, segments: list[Segment]) -> None:
        with self.transaction():
            self.db.execute(
                "INSERT OR IGNORE INTO sources VALUES (?, ?)", (source.id, source.model_dump_json())
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO segments VALUES (?, ?, ?)",
                ((source.id, segment.index, segment.model_dump_json()) for segment in segments),
            )
            self.enqueue("extract", source.id)

    def enqueue(self, stage: Stage, item_id: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO jobs VALUES (?, ?, 'pending')", (stage, item_id))

    def pending(self, stage: Stage) -> list[str]:
        return [
            row["item_id"]
            for row in self.db.execute(
                "SELECT item_id FROM jobs WHERE stage=? AND state!='complete' ORDER BY item_id",
                (stage,),
            )
        ]

    def run(
        self, stage: Stage, item_id: str, action: Callable[[], None], implementation: str
    ) -> None:
        with self._record_failures(stage, item_id, implementation), self.transaction():
            if not self._job_unfinished(stage, item_id):
                return
            action()
            self.record_attempt(stage, item_id, None, implementation)

    def run_extraction(
        self,
        source_id: str,
        extract_segment: Callable[[Segment], Extraction],
        publish_segment: Callable[[Segment, Extraction], None],
        implementation: str,
    ) -> None:
        with self._record_failures("extract", source_id, implementation):
            if not self._job_unfinished("extract", source_id):
                return
            missing = self.db.execute(
                """SELECT s.ordinal FROM segments s
                   LEFT JOIN extraction_checkpoints c USING (source_id, ordinal)
                   WHERE s.source_id=? AND c.ordinal IS NULL ORDER BY s.ordinal""",
                (source_id,),
            ).fetchall()
            for row in missing:
                # Recheck under the write lock so another runner cannot duplicate the call.
                with self.transaction():
                    if not self._job_unfinished("extract", source_id):
                        return
                    self._checkpoint_segment(
                        source_id, row["ordinal"], extract_segment, implementation
                    )

        def publish() -> None:
            rows = self.db.execute(
                """SELECT s.payload AS segment, c.payload AS extraction
                   FROM segments s LEFT JOIN extraction_checkpoints c USING (source_id, ordinal)
                   WHERE s.source_id=? ORDER BY s.ordinal""",
                (source_id,),
            )
            for row in rows:
                if row["extraction"] is None:
                    raise EngineError("Source segments changed during extraction. Retry to resume.")
                publish_segment(
                    Segment.model_validate_json(row["segment"]),
                    Extraction.model_validate_json(row["extraction"]),
                )

        self.run("extract", source_id, publish, implementation)

    def _checkpoint_segment(
        self,
        source_id: str,
        ordinal: int,
        extract_segment: Callable[[Segment], Extraction],
        implementation: str,
    ) -> None:
        row = self.db.execute(
            """SELECT s.payload FROM segments s
               LEFT JOIN extraction_checkpoints c USING (source_id, ordinal)
               WHERE s.source_id=? AND s.ordinal=? AND c.ordinal IS NULL""",
            (source_id, ordinal),
        ).fetchone()
        if row is None:
            return
        result = extract_segment(Segment.model_validate_json(row["payload"]))
        self.db.execute(
            "INSERT INTO extraction_checkpoints VALUES (?, ?, ?, ?, ?)",
            (source_id, ordinal, result.model_dump_json(), now().isoformat(), implementation),
        )

    def _job_unfinished(self, stage: Stage, item_id: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM jobs WHERE stage=? AND item_id=? AND state!='complete'",
                (stage, item_id),
            ).fetchone()
            is not None
        )

    @contextmanager
    def _record_failures(self, stage: Stage, item_id: str, implementation: str) -> Iterator[None]:
        try:
            yield
        except Exception as exc:
            error = str(exc) if isinstance(exc, EngineError) else type(exc).__name__
            with self.transaction():
                self.record_attempt(stage, item_id, error, implementation)
            if isinstance(exc, EngineError):
                raise
            raise EngineError(f"{stage} failed ({error}).") from exc

    def record_attempt(
        self, stage: Stage, item_id: str, error: str | None, implementation: str
    ) -> None:
        self.db.execute(
            "INSERT INTO attempts(stage,item_id,finished_at,error,implementation) "
            "VALUES (?,?,?,?,?)",
            (stage, item_id, now().isoformat(), error, implementation),
        )
        self.db.execute(
            "UPDATE jobs SET state=? WHERE stage=? AND item_id=? AND state!='complete'",
            ("failed" if error is not None else "complete", stage, item_id),
        )

    def source_claims(self, source_id: str) -> list[str]:
        return [
            row["claim_id"]
            for row in self.db.execute(
                "SELECT DISTINCT claim_id FROM occurrences WHERE source_id=? ORDER BY claim_id",
                (source_id,),
            )
        ]

    def latest_evaluation(self, claim_id: str) -> Evaluation | None:
        row = self.db.execute(
            "SELECT payload FROM evaluations WHERE claim_id=? ORDER BY version DESC LIMIT 1",
            (claim_id,),
        ).fetchone()
        return Evaluation.model_validate_json(row["payload"]) if row else None

    def claim_detail(self, claim_id: str) -> dict:
        row = self.db.execute("SELECT payload FROM claims WHERE id=?", (claim_id,)).fetchone()
        if row is None:
            raise EngineError(f"Unknown claim ID {claim_id}.")
        evaluations = []
        for evaluation in self.db.execute(
            "SELECT version, payload, reasoner FROM evaluations WHERE claim_id=? ORDER BY version",
            (claim_id,),
        ):
            entry = json.loads(evaluation["payload"])
            entry["reasoner"] = evaluation["reasoner"]
            entry["evidence"] = [
                {
                    "publication": json.loads(item["publication"]),
                    "appraisal": json.loads(item["appraisal"]) if item["appraisal"] else None,
                    "exclusion": item["exclusion"],
                }
                for item in self.db.execute(
                    "SELECT publication,appraisal,exclusion FROM evidence "
                    "WHERE claim_id=? AND version=? ORDER BY publication_id",
                    (claim_id, evaluation["version"]),
                )
            ]
            evaluations.append(entry)
        run = self.db.execute(
            "SELECT * FROM research_runs WHERE claim_id=?", (claim_id,)
        ).fetchone()
        queries = [
            dict(item)
            for item in self.db.execute(
                """SELECT q.ordinal, q.intent, q.query, count(h.rank) AS hits
                   FROM research_queries q LEFT JOIN search_hits h USING (claim_id, ordinal)
                   WHERE q.claim_id=? GROUP BY q.ordinal ORDER BY q.ordinal""",
                (claim_id,),
            )
        ]
        return {
            "profile": self.mode.value,
            "id": claim_id,
            "claim": json.loads(row["payload"]),
            "occurrences": [
                {
                    "source_id": occurrence["source_id"],
                    "segment": occurrence["ordinal"],
                    "provenance": {
                        key: value
                        for key, value in json.loads(occurrence["segment_payload"]).items()
                        if key in {"start_offset", "timestamp", "end_timestamp", "speaker"}
                    },
                    **json.loads(occurrence["payload"]),
                }
                for occurrence in self.db.execute(
                    """SELECT o.source_id,o.ordinal,o.payload,s.payload AS segment_payload
                       FROM occurrences o JOIN segments s USING (source_id, ordinal)
                       WHERE o.claim_id=? ORDER BY o.source_id,o.ordinal,o.id""",
                    (claim_id,),
                )
            ],
            "research": {**dict(run), "queries": queries} if run else None,
            "evaluations": evaluations,
        }
