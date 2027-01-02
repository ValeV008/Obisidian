import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from knowledge_engine.cli import app
from knowledge_engine.config import EngineError, Settings
from knowledge_engine.ingestion import LocalTranscripts
from knowledge_engine.models import Appraisal, Extraction, Mode, Publication, Verdict, digest
from knowledge_engine.providers.demo import (
    INTERVENTION,
    OPINION,
    DemoLiterature,
    DemoReasoner,
)
from knowledge_engine.store import Store
from knowledge_engine.vault import Vault, render
from knowledge_engine.workflow import Workflow

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "examples/synthetic-transcript.txt"


def cli(tmp_path: Path, *commands: str, demo: bool = True):
    profile = ["--demo"] if demo else []
    return CliRunner().invoke(
        app,
        [
            *profile,
            "--db",
            str(tmp_path / "engine.db"),
            "--vault",
            str(tmp_path / "vault"),
            *commands,
        ],
    )


def test_full_cli_demo_and_idempotent_export(tmp_path):
    result = cli(tmp_path, "process", str(SAMPLE))
    assert result.exit_code == 0, result.output
    assert "Updated 12 generated notes" in result.output
    vault = tmp_path / "vault"
    exported = {path: path.read_bytes() for path in vault.rglob("*.md")}
    assert len(exported) == 12
    assert vault / "Claims/Alternating amber desk lights.md" in exported
    assert all(not re.search(r" - [0-9a-f]{12}$", path.stem) for path in exported)
    links = []
    for note in exported.values():
        content = note.decode()
        assert "Synthetic demonstration data" in content
        assert "knowledge_engine_generated: true" in content
        links.extend(re.findall(r"\[\[([^|\]\n]+)\|", content))
    assert links
    assert all(vault / f"{target}.md" in exported for target in links)
    status = json.loads(cli(tmp_path, "status").output)
    assert status["sources"] == 1
    assert status["claims"] == 2
    assert sum(job["total"] for job in status["jobs"]) == 5
    listing = json.loads(cli(tmp_path, "claims", "list").output)
    claim_id = next(item["id"] for item in listing["claims"] if item["status"] == "INCONCLUSIVE")
    detail = json.loads(cli(tmp_path, "claims", "show", claim_id).output)
    (evaluation,) = detail["evaluations"]
    assert evaluation["supporting"] == ["synthetic-amber-positive"]
    assert evaluation["contradicting"] == ["synthetic-amber-negative"]
    assert evaluation["certainty"] == "VERY_LOW"
    assert evaluation["human_review_required"]
    assert detail["occurrences"][0]["provenance"]["timestamp"] == "00:00:08"
    assert [query["hits"] for query in detail["research"]["queries"]] == [2, 1, 1]

    repeated = cli(tmp_path, "process", str(SAMPLE))
    assert repeated.exit_code == 0, repeated.output
    assert "Updated 0 generated notes" in repeated.output
    assert {path: path.read_bytes() for path in vault.rglob("*.md")} == exported
    assert json.loads(cli(tmp_path, "status").output) == status


@pytest.mark.parametrize("hashed_suffix", [False, True])
def test_sync_recovers_links_and_legacy_files_after_an_edit_conflict(tmp_path, hashed_suffix):
    assert cli(tmp_path, "process", str(SAMPLE)).exit_code == 0
    store = Store(tmp_path / "engine.db", Mode.DEMO)
    try:
        legacy_root = tmp_path / "legacy-vault"
        vault = Vault(legacy_root, store)
        vault.initialize()
        legacy = render(store)
        legacy_paths = {}
        for note in legacy:
            path = note.path
            if hashed_suffix and note.tag not in {"index", "annotation"}:
                folder = path.rpartition("/")[0]
                path = f"{folder}/Previous title - {digest(path)[:12]}"
            legacy_paths[note.path] = path
        wiki_target = re.compile(r"(?<=\[\[)([^|\]\n]+)(?=\|)")
        for note in legacy:
            body = wiki_target.sub(lambda match: legacy_paths[match[0]], note.body)
            vault._write(replace(note, body=body), path=legacy_paths[note.path])

        evidence = next(note for note in legacy if note.tag == "evidence")
        old_path = legacy_paths[evidence.path]
        edited_path = legacy_root / f"{old_path}.md"
        original = edited_path.read_bytes()
        edited = original + b"\nPersonal annotation\n"
        edited_path.write_bytes(edited)
        manual_path = legacy_root / "Claims/ALTERNATING AMBER DESK LIGHTS.md"
        manual_path.write_text("Manual note", encoding="utf-8")
        claim_path = legacy_root / "Claims/Alternating amber desk lights - 2.md"
        legacy_files = {legacy_root / f"{path}.md" for path in legacy_paths.values()}
        index_path = legacy_root / "Indexes/Knowledge.md"
        annotation_path = next(
            legacy_root / f"{note.path}.md" for note in legacy if note.tag == "annotation"
        )

        def vault_links():
            return {
                target
                for path in legacy_root.rglob("*.md")
                for target in wiki_target.findall(path.read_text(encoding="utf-8"))
            }

        updated, conflicts = vault.sync()
        assert updated > 0
        assert len(conflicts) == 1
        assert conflicts[0].startswith(
            f"Preserved manually authored or edited note {old_path}.md. "
            "Updated projection preview: "
        )
        assert len(list(legacy_root.glob("ConflictPreviews/*-preview.md"))) == 1
        assert edited_path.read_bytes() == edited
        assert all(path.is_file() for path in legacy_files)
        assert claim_path.is_file()
        assert old_path in wiki_target.findall(index_path.read_text(encoding="utf-8"))
        assert all((legacy_root / f"{target}.md").is_file() for target in vault_links())
        assigned_files = set(legacy_root.rglob("*.md")) - legacy_files

        edited_path.write_bytes(original)
        assert vault.sync()[1] == []
        assert all(not path.exists() for path in legacy_files - {index_path, annotation_path})
        assert all(path.is_file() for path in assigned_files)
        assert manual_path.read_text(encoding="utf-8") == "Manual note"
        assert len(list(legacy_root.rglob("*.md"))) == len(legacy) + 2
        links = vault_links()
        assert old_path not in links
        assert all((legacy_root / f"{target}.md").is_file() for target in links)
        assert vault.sync() == (0, [])
    finally:
        store.close()


def test_cross_source_duplicate_merges_only_equivalent_claim(tmp_path):
    additional = tmp_path / "additional.txt"
    additional.write_text(f"[02:14] Taylor: {INTERVENTION}\n", encoding="utf-8")
    assert cli(tmp_path, "process", str(SAMPLE)).exit_code == 0
    assert cli(tmp_path, "process", str(additional)).exit_code == 0
    status = json.loads(cli(tmp_path, "status").output)
    assert (status["sources"], status["claims"]) == (2, 2)
    interventions = [
        path.read_text()
        for path in (tmp_path / "vault/Claims").glob("*.md")
        if "INCONCLUSIVE" in path.read_text()
    ]
    (content,) = interventions
    assert "Avery" in content and "Taylor" in content
    assert content.count("[[Reviews/") == 1


def test_missing_credentials_persists_failed_stage(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = cli(tmp_path, "process", str(SAMPLE), demo=False)
    assert result.exit_code == 1
    assert "OPENAI_API_KEY" in result.output
    status = json.loads(cli(tmp_path, "status", demo=False).output)
    assert status["sources"] == 1
    assert status["claims"] == 0
    assert status["jobs"] == [{"stage": "extract", "state": "failed", "total": 1}]
    assert "OPENAI_API_KEY" in status["recent_failures"][0]["error"]


def test_synthetic_database_and_vault_are_isolated(tmp_path):
    assert cli(tmp_path, "init").exit_code == 0
    result = cli(tmp_path, "init", demo=False)
    assert result.exit_code == 1
    assert "other profile" in result.output
    result = CliRunner().invoke(
        app,
        [
            "--db",
            str(tmp_path / "production.db"),
            "--vault",
            str(tmp_path / "vault"),
            "init",
        ],
    )
    assert result.exit_code == 1
    assert "different database or profile" in result.output


@pytest.fixture
def engine(tmp_path):
    config = Settings(database=tmp_path / "demo.db", vault=tmp_path / "vault", mode=Mode.DEMO)
    store = Store(config.database, config.mode)
    try:
        yield config, store
    finally:
        store.close()


def test_extraction_splits_compound_claim_and_preserves_original(engine, tmp_path):
    config, store = engine
    sentence = f"{INTERVENTION} {OPINION}"
    path = tmp_path / "combined.txt"
    path.write_text(f"[00:04] Avery: {sentence}", encoding="utf-8")

    class SplitReasoner(DemoReasoner):
        def generate(self, contract, instruction, data):
            if contract is Extraction:
                positive = self._extract(INTERVENTION)["claims"][0]
                opinion = self._extract(OPINION)["claims"][0]
                for claim in (positive, opinion):
                    claim["excerpt"] = sentence
                return Extraction.model_validate_json(json.dumps({"claims": [positive, opinion]}))
            return super().generate(contract, instruction, data)

    source, segments = LocalTranscripts(config.max_source_bytes).read(path)
    store.ingest(source, segments)
    workflow = Workflow(store, SplitReasoner(), DemoLiterature(), config)
    workflow.process(source.id)
    details = [store.claim_detail(key) for key in store.source_claims(source.id)]
    assert {detail["claim"]["original"] for detail in details} == {OPINION, INTERVENTION}
    for detail in details:
        assert detail["occurrences"][0]["excerpt"] == sentence
    opinion = next(item for item in details if item["claim"]["original"] == OPINION)
    assert opinion["evaluations"][0]["verdict"] == Verdict.NONEMPIRICAL
    assert opinion["research"]["queries"] == []


def test_research_retry_preserves_prior_stages_and_attempt_history(engine):
    config, store = engine

    class IntermittentLiterature(DemoLiterature):
        def search(self, query, limit):
            if "improved" in query:
                raise EngineError("fixture service unavailable")
            return super().search(query, limit)

    source, segments = LocalTranscripts(config.max_source_bytes).read(SAMPLE)
    store.ingest(source, segments)
    failing = Workflow(store, DemoReasoner(), IntermittentLiterature(), config)
    failing.extract(source.id)
    claim_id = next(
        key
        for key in store.source_claims(source.id)
        if store.claim_detail(key)["claim"]["empirical"]
    )
    with pytest.raises(EngineError, match="fixture service unavailable"):
        failing.research(claim_id)
    assert store.claim_detail(claim_id)["research"] is None
    assert store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 0
    retry = Workflow(store, DemoReasoner(), DemoLiterature(), config)
    retry.process(source.id)
    assert store.latest_evaluation(claim_id).verdict == Verdict.INCONCLUSIVE
    assert store.db.execute("SELECT count(*) FROM research_queries").fetchone()[0] == 3
    assert store.db.execute("SELECT error FROM attempts WHERE error IS NOT NULL").fetchone()[0] == (
        "fixture service unavailable"
    )


def test_appraisal_rejects_fabricated_quote_and_recovers(engine):
    config, store = engine

    class InventingReasoner(DemoReasoner):
        def generate(self, contract, instruction, data):
            result = super().generate(contract, instruction, data)
            if contract is Appraisal:
                return result.model_copy(update={"quote": "Invented abstract quote."})
            return result

    source, segments = LocalTranscripts(config.max_source_bytes).read(SAMPLE)
    store.ingest(source, segments)
    with pytest.raises(EngineError, match="quote was not present"):
        Workflow(store, InventingReasoner(), DemoLiterature(), config).process(source.id)
    assert store.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0
    Workflow(store, DemoReasoner(), DemoLiterature(), config).process(source.id)
    assert store.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 2


def test_rejects_real_publication_from_misconfigured_demo_adapter(engine):
    config, store = engine

    class Misconfigured(DemoLiterature):
        def search(self, query, limit):
            return [
                Publication.model_validate(
                    {
                        **self.publications[0].model_dump(),
                        "fixture_id": None,
                        "pmid": "1234",
                    }
                )
            ]

    source, segments = LocalTranscripts(config.max_source_bytes).read(SAMPLE)
    store.ingest(source, segments)
    with pytest.raises(EngineError, match="provenance"):
        Workflow(store, DemoReasoner(), Misconfigured(), config).process(source.id)
    assert store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 0


def test_absence_of_abstract_evidence_is_unverified(engine):
    config, store = engine

    class NoAbstractLiterature(DemoLiterature):
        def search(self, query, limit):
            return [self.publications[0].model_copy(update={"abstract": None})]

    source, segments = LocalTranscripts(config.max_source_bytes).read(SAMPLE)
    store.ingest(source, segments)
    Workflow(store, DemoReasoner(), NoAbstractLiterature(), config).process(source.id)
    claim_id = next(
        key
        for key in store.source_claims(source.id)
        if store.claim_detail(key)["claim"]["empirical"]
    )
    (evaluation,) = store.claim_detail(claim_id)["evaluations"]
    assert evaluation["verdict"] == Verdict.UNVERIFIED
    assert evaluation["certainty"] == "NOT_ASSESSED"
    (record,) = evaluation["evidence"]
    assert record["appraisal"] is None
    assert record["exclusion"] == "No abstract was available."
    assert evaluation["supporting"] == evaluation["contradicting"] == []
