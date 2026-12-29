import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from knowledge_engine.config import EngineError, Settings
from knowledge_engine.ingestion import LocalTranscripts
from knowledge_engine.models import Extraction, Mode
from knowledge_engine.providers.demo import (
    INTERVENTION,
    OPINION,
    DemoLiterature,
    DemoReasoner,
)
from knowledge_engine.store import SCHEMA_V1, Store
from knowledge_engine.vault import Vault
from knowledge_engine.workflow import Workflow


class RecordingReasoner(DemoReasoner):
    def __init__(self, fail_at=None, failure=None):
        self.segments = []
        self.fail_at = fail_at
        self.failure = failure

    def generate(self, contract, instruction, data):
        if contract is Extraction:
            ordinal = data["index"]
            self.segments.append(ordinal)
            if ordinal == self.fail_at:
                raise self.failure
            if data["text"] == "No claims here.":
                return Extraction(claims=[])
        return super().generate(contract, instruction, data)


def configuration(tmp_path: Path) -> Settings:
    return Settings(database=tmp_path / "demo.db", vault=tmp_path / "vault", mode=Mode.DEMO)


def transcript(tmp_path: Path, text: str, name: str = "transcript.txt"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return LocalTranscripts(10_000).read(path)


@pytest.mark.parametrize("failure_type", [KeyboardInterrupt, EngineError])
def test_resume_after_reopening_skips_completed_and_empty_segments(tmp_path, failure_type):
    config = configuration(tmp_path)
    source, segments = transcript(tmp_path, f"{INTERVENTION}\nNo claims here.\n{OPINION}\n")
    interrupted = RecordingReasoner(fail_at=2, failure=failure_type("provider stopped"))

    with closing(Store(config.database, config.mode)) as store:
        store.ingest(source, segments)
        with pytest.raises(failure_type):
            Workflow(store, interrupted, DemoLiterature(), config).extract(source.id)
        assert interrupted.segments == [0, 1, 2]
        checkpoints = store.db.execute(
            "SELECT ordinal, payload FROM extraction_checkpoints ORDER BY ordinal"
        ).fetchall()
        assert [row["ordinal"] for row in checkpoints] == [0, 1]
        assert Extraction.model_validate_json(checkpoints[1]["payload"]).claims == []
        assert store.source_claims(source.id) == []
        assert store.pending("research") == []
        assert store.pending("extract") == [source.id]

    with closing(Store(config.database, config.mode)) as store:
        resumed = RecordingReasoner()
        workflow = Workflow(store, resumed, DemoLiterature(), config)
        workflow.process(source.id)
        workflow.process(source.id)
        assert resumed.segments == [2]
        assert len(store.source_claims(source.id)) == 2
        assert store.db.execute("SELECT count(*) FROM occurrences").fetchone()[0] == 2
        assert store.pending("extract") == []
        assert [
            row[0]
            for row in store.db.execute(
                "SELECT error FROM attempts WHERE stage='extract' ORDER BY id"
            )
        ] == ([None] if failure_type is KeyboardInterrupt else ["provider stopped", None])


def test_failure_publishing_claims_can_retry_without_calling_reasoner(tmp_path):
    config = configuration(tmp_path)
    source, segments = transcript(tmp_path, f"{INTERVENTION}\n{OPINION}\n")

    class FailingPublisher(Workflow):
        def _save_claim(self, source_id, part, draft):
            super()._save_claim(source_id, part, draft)
            if part.index == 1:
                raise EngineError("publishing interrupted")

    with closing(Store(config.database, config.mode)) as store:
        store.ingest(source, segments)
        reasoner = RecordingReasoner()
        with pytest.raises(EngineError, match="publishing interrupted"):
            FailingPublisher(store, reasoner, DemoLiterature(), config).extract(source.id)
        assert reasoner.segments == [0, 1]
        assert store.db.execute("SELECT count(*) FROM claims").fetchone()[0] == 0
        assert store.pending("research") == []
        assert store.db.execute("SELECT count(*) FROM extraction_checkpoints").fetchone()[0] == 2

    with closing(Store(config.database, config.mode)) as store:
        reasoner = RecordingReasoner()
        Workflow(store, reasoner, DemoLiterature(), config).extract(source.id)
        assert reasoner.segments == []
        assert len(store.source_claims(source.id)) == 2
        assert len(store.pending("research")) == 2


def test_invalid_excerpt_does_not_create_checkpoint(tmp_path):
    config = configuration(tmp_path)
    source, segments = transcript(tmp_path, f"{OPINION}\n{INTERVENTION}\n")

    class MismatchedReasoner(RecordingReasoner):
        def generate(self, contract, instruction, data):
            if contract is Extraction and data["index"] == 1:
                other_segment = {**data, "text": OPINION}
                return super().generate(contract, instruction, other_segment)
            return super().generate(contract, instruction, data)

    with closing(Store(config.database, config.mode)) as store:
        store.ingest(source, segments)
        with pytest.raises(EngineError, match="excerpt was not present"):
            Workflow(store, MismatchedReasoner(), DemoLiterature(), config).extract(source.id)
        assert [
            row[0] for row in store.db.execute("SELECT ordinal FROM extraction_checkpoints")
        ] == [0]
        reasoner = RecordingReasoner()
        Workflow(store, reasoner, DemoLiterature(), config).extract(source.id)
        assert reasoner.segments == [1]


def test_migration_preserves_existing_assessments_attempts_and_vault(tmp_path):
    config = configuration(tmp_path)
    source, segments = transcript(tmp_path, f"{INTERVENTION}\n{OPINION}\n")
    pending, pending_segments = transcript(tmp_path, OPINION, name="pending.txt")
    with closing(Store(config.database, config.mode)) as store:
        store.ingest(source, segments)
        store.ingest(pending, pending_segments)
        workflow = Workflow(store, DemoReasoner(), DemoLiterature(), config)
        workflow.process(source.id)
        store.record_attempt("extract", pending.id, "legacy failure", "legacy reasoner")
        instance_id = store.instance_id
        claims = [store.claim_detail(key) for key in store.source_claims(source.id)]
        Vault(config.vault, store).sync()
        notes = {path: path.read_bytes() for path in config.vault.rglob("*.md")}
        assert notes
        # The schema change is additive. Remove the new table to restore the v1 layout.
        with store.transaction():
            store.db.execute("DROP TABLE extraction_checkpoints")
            store.db.execute("PRAGMA user_version = 1")

    with closing(Store(config.database, config.mode)) as store:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert store.instance_id == instance_id
        assert [store.claim_detail(key) for key in store.source_claims(source.id)] == claims
        assert Vault(config.vault, store).sync() == (0, [])
        assert {path: path.read_bytes() for path in notes} == notes
        assert store.pending("extract") == [pending.id]
        assert store.db.execute("SELECT count(*) FROM extraction_checkpoints").fetchone()[0] == 0
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
        reasoner = RecordingReasoner()
        workflow = Workflow(store, reasoner, DemoLiterature(), config)
        workflow.process(source.id)
        assert reasoner.segments == []
        workflow.extract(pending.id)
        assert reasoner.segments == [0]
        assert [
            row[0]
            for row in store.db.execute(
                "SELECT error FROM attempts WHERE stage='extract' AND item_id=? ORDER BY id",
                (pending.id,),
            )
        ] == ["legacy failure", None]


def test_migration_checks_profile_before_upgrading_and_can_reopen(tmp_path):
    config = configuration(tmp_path)
    with closing(sqlite3.connect(config.database, isolation_level=None)) as connection:
        connection.executescript(SCHEMA_V1)
        connection.execute("INSERT INTO profile VALUES (1, 'demo', 'legacy-vault-id')")
        with pytest.raises(EngineError, match="other profile"):
            Store(config.database, Mode.PRODUCTION)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1

    for _ in range(2):
        with closing(Store(config.database, config.mode)) as store:
            assert store.db.execute("PRAGMA user_version").fetchone()[0] == 2
            assert store.instance_id == "legacy-vault-id"
            assert (
                store.db.execute("SELECT count(*) FROM extraction_checkpoints").fetchone()[0] == 0
            )
