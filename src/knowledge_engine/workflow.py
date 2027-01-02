"""Deterministic orchestration across extraction, research, appraisal and persistence."""

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from typing import TypeVar

from pydantic import ValidationError

from . import prompts
from .config import EngineError, Settings
from .ingestion import SEGMENTATION_VERSION
from .models import (
    Appraisal,
    Certainty,
    ClaimDraft,
    Contract,
    Design,
    Evaluation,
    Extraction,
    Kind,
    Mode,
    Plan,
    Publication,
    Segment,
    Stance,
    Verdict,
    digest,
    now,
)
from .providers.interfaces import Literature, Reasoner
from .store import Stage, Store

T = TypeVar("T", bound=Contract)


def canonical(text: str | None) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").split())


def fingerprint(draft: ClaimDraft) -> str:
    context = [
        draft.statement,
        draft.population,
        draft.conditions,
        draft.intervention,
        draft.dosage,
        draft.outcome,
        draft.comparator,
        draft.time_horizon,
    ]
    return digest(json.dumps([draft.researchable, *map(canonical, context)], ensure_ascii=False))


DECISION_POLICY_VERSION = "scope-aware-1"


def _population_scope_matches(claim: str | None, study: str | None) -> bool | None:
    """Return whether a study population directly matches the claim population.

    Missing population descriptions remain unknown. Broad human/animal mismatches are
    conclusive evidence of indirectness; otherwise use conservative token overlap.
    """
    if not claim or not claim.strip():
        return True
    if not study or not study.strip():
        return None
    claim_text, study_text = claim.casefold(), study.casefold()
    human = re.compile(r"\b(human|people|person|patient|adult|child|children|women|men)\b")
    animal = re.compile(r"\b(mouse|mice|rat|rats|rodent|rodents|animal|animals|murine)\b")
    claim_human, study_human = bool(human.search(claim_text)), bool(human.search(study_text))
    claim_animal, study_animal = bool(animal.search(claim_text)), bool(animal.search(study_text))
    if (claim_human and study_animal) or (claim_animal and study_human):
        return False
    if claim_text in study_text or study_text in claim_text:
        return True

    def words(value: str) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", value)) - {
            "human",
            "people",
            "person",
            "patient",
            "patients",
            "study",
            "studies",
            "with",
            "and",
            "the",
            "of",
            "in",
            "for",
            "adult",
            "adults",
        }

    claim_words, study_words = words(claim_text), words(study_text)
    return bool(claim_words and claim_words <= study_words)


def _scope_text_matches(claim: str | None, study: str | None) -> bool | None:
    if not claim or not claim.strip():
        return True
    if not study or not study.strip():
        return None
    claim_text = canonical(claim).casefold()
    study_text = canonical(study).casefold()
    if claim_text in study_text or study_text in claim_text:
        return True

    def words(value: str) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", value)) - {
            "the",
            "and",
            "with",
            "for",
            "of",
            "in",
            "to",
            "a",
            "an",
        }

    claim_words = words(claim_text)
    study_words = words(study_text)
    if claim_words and claim_words <= study_words:
        return True
    if claim_words and study_words and not claim_words.intersection(study_words):
        return False
    return None


def _appraisal_directness(claim: ClaimDraft, item: Appraisal) -> bool | None:
    dimensions = [
        _population_scope_matches(claim.population, item.population),
        _scope_text_matches(claim.intervention, item.intervention),
        _scope_text_matches(claim.dosage, item.intervention),
        _scope_text_matches(claim.comparator, item.comparator),
        _scope_text_matches(claim.outcome, item.outcomes),
        _scope_text_matches(claim.time_horizon, item.time_horizon),
    ]
    if False in dimensions:
        return False
    return None if None in dimensions else True


def infer_verdict(
    researchable: bool,
    appraisals: dict[str, Appraisal],
    population: str | None = None,
    claim: ClaimDraft | None = None,
) -> Verdict:
    if not researchable:
        return Verdict.NONEMPIRICAL
    stances = {
        item.stance
        for item in appraisals.values()
        if item.relevant
        and (
            _appraisal_directness(claim, item)
            if claim
            else _population_scope_matches(population, item.population)
        )
        is True
    }
    if not stances:
        return Verdict.UNVERIFIED
    positive = bool(stances & {Stance.SUPPORTS, Stance.PARTIAL})
    if Stance.MIXED in stances or (positive and Stance.CONTRADICTS in stances):
        return Verdict.INCONCLUSIVE
    if Stance.CONTRADICTS in stances:
        return Verdict.CONTRADICTED
    if Stance.SUPPORTS in stances:
        return Verdict.SUPPORTED
    return Verdict.PARTIAL if positive else Verdict.INCONCLUSIVE


CONCLUSIONS = {
    Verdict.NONEMPIRICAL: "The source proposition is outside empirical verification as stated.",
    Verdict.UNVERIFIED: "The bounded search yielded no assessable, relevant evidence.",
    Verdict.INCONCLUSIVE: "The evidence does not establish a clear direction for the claim.",
    Verdict.CONTRADICTED: "The appraised evidence weighs against the claim as stated.",
    Verdict.SUPPORTED: "The appraised evidence supports the claim at the stated scope.",
    Verdict.PARTIAL: "The appraised evidence supports only part of the claim as stated.",
}


class Workflow:
    def __init__(
        self, store: Store, reasoner: Reasoner, literature: Literature, settings: Settings
    ):
        if literature.mode != store.mode or settings.mode != store.mode:
            raise EngineError("Provider and database profiles must match.")
        self.store = store
        self.db = store.db
        self.reasoner = reasoner
        self.literature = literature
        self.settings = settings

    def _generate(self, contract: type[T], instruction: str, data: dict) -> T:
        result = self.reasoner.generate(contract, instruction, data)
        try:
            if not isinstance(result, contract):
                raise TypeError
            # Revalidate custom adapters, including instances built without validation.
            return contract.model_validate_json(result.model_dump_json())
        except (TypeError, ValueError, ValidationError):
            raise EngineError(f"Reasoner returned invalid {contract.__name__} data.") from None

    def _claim(self, claim_id: str) -> ClaimDraft:
        row = self.db.execute("SELECT payload FROM claims WHERE id=?", (claim_id,)).fetchone()
        if row is None:
            raise EngineError(f"Unknown claim ID {claim_id}.")
        return ClaimDraft.model_validate_json(row["payload"])

    def _model_identity(self) -> str:
        return f"{self.reasoner.identity}/{prompts.VERSION}"

    def extract(self, source_id: str) -> None:
        def publish(part: Segment, result: Extraction) -> None:
            for draft in result.claims:
                self._save_claim(source_id, part, draft)

        implementation = f"{self._model_identity()}/segmenter/{SEGMENTATION_VERSION}"
        self.store.run_extraction(source_id, self._extract_segment, publish, implementation)

    def _extract_segment(self, part: Segment) -> Extraction:
        result = self._generate(Extraction, prompts.EXTRACT, part.model_dump(mode="json"))
        owned_claims = []
        for draft in result.claims:
            if draft.excerpt not in part.text:
                raise EngineError("Extracted excerpt was not present in the source segment.")
            if part.source_map:
                positions = []
                start = part.text.find(draft.excerpt)
                while start >= 0:
                    end = start + len(draft.excerpt)
                    if any(
                        span.owned and span.analysis_start < end and span.analysis_end > start
                        for span in part.source_map
                    ):
                        positions.append(start)
                    start = part.text.find(draft.excerpt, start + 1)
                if not positions:
                    continue
            owned_claims.append(draft)
        return Extraction(claims=owned_claims)

    def _save_claim(self, source_id: str, part: Segment, draft: ClaimDraft) -> None:
        key = fingerprint(draft)
        claim_id = key[:32]
        draft_json = draft.model_dump_json()
        self.db.execute(
            "INSERT INTO claims VALUES (?, ?, ?, ?) ON CONFLICT(fingerprint) DO NOTHING",
            (claim_id, key, canonical(draft.statement), draft_json),
        )
        occurrence_id = digest(f"{claim_id}:{source_id}:{part.index}:{draft_json}")[:32]
        self.db.execute(
            "INSERT OR IGNORE INTO occurrences VALUES (?, ?, ?, ?, ?)",
            (occurrence_id, claim_id, source_id, part.index, draft_json),
        )
        concepts = {"topic": draft.topics, "problem": draft.problems, "solution": []}
        if draft.kind in {Kind.HEALTH, Kind.SOLUTION} and draft.intervention:
            concepts["solution"].append(draft.intervention)
        for kind, labels in concepts.items():
            for value in labels:
                label = canonical(value)
                if not label:
                    continue
                identity = claim_id if kind == "solution" else label.casefold()
                concept_id = digest(f"{kind}:{identity}")[:32]
                self.db.execute(
                    "INSERT OR IGNORE INTO concepts VALUES (?, ?, ?)", (concept_id, kind, label)
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO claim_concepts VALUES (?, ?)", (claim_id, concept_id)
                )
        self.store.enqueue("research", claim_id)

    def research(self, claim_id: str) -> None:
        def action() -> None:
            draft = self._claim(claim_id)
            run = self.db.execute(
                "SELECT question FROM research_runs WHERE claim_id=?", (claim_id,)
            ).fetchone()
            if run is None:
                plan = (
                    self._generate(Plan, prompts.PLAN, self._research_context(draft))
                    if draft.researchable
                    else None
                )
                with self.store.transaction():
                    self.db.execute(
                        "INSERT INTO research_runs VALUES (?, ?, ?, ?, ?)",
                        (
                            claim_id,
                            plan.question if plan else None,
                            self.literature.identity,
                            self._model_identity(),
                            now().isoformat(),
                        ),
                    )
                    for position, query in enumerate(plan.queries if plan else []):
                        self.db.execute(
                            "INSERT INTO research_queries VALUES (?, ?, ?, ?)",
                            (claim_id, position, query.intent, query.text),
                        )

            queries = self.db.execute(
                "SELECT ordinal,intent,query FROM research_queries WHERE claim_id=? "
                "ORDER BY ordinal",
                (claim_id,),
            ).fetchall()
            for query in queries:
                identity = digest(json.dumps([query["intent"], query["query"]], ensure_ascii=False))
                saved = self.db.execute(
                    "SELECT payload,implementation FROM research_query_checkpoints "
                    "WHERE claim_id=? AND query_identity=?",
                    (claim_id, identity),
                ).fetchone()
                if saved and saved["implementation"] != self.literature.identity:
                    with self.store.transaction():
                        self.db.execute(
                            "DELETE FROM research_query_checkpoints "
                            "WHERE claim_id=? AND query_identity=?",
                            (claim_id, identity),
                        )
                    saved = None
                if saved is None:
                    results = self.literature.search(
                        query["query"], self.settings.results_per_query
                    )
                    publications = [
                        Publication.model_validate_json(result.model_dump_json())
                        for result in results[: self.settings.results_per_query]
                    ]
                    if any(
                        bool(publication.fixture_id) != (self.store.mode == Mode.DEMO)
                        for publication in publications
                    ):
                        raise EngineError(
                            "Publication provenance does not match the database profile."
                        )
                    payload = json.dumps(
                        [item.model_dump(mode="json") for item in publications], ensure_ascii=False
                    )
                    with self.store.transaction():
                        self.db.execute(
                            "INSERT OR IGNORE INTO research_query_checkpoints "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                claim_id,
                                identity,
                                query["intent"],
                                query["query"],
                                payload,
                                now().isoformat(),
                                self.literature.identity,
                            ),
                        )

            with self.store.transaction():
                for query in queries:
                    identity = digest(
                        json.dumps([query["intent"], query["query"]], ensure_ascii=False)
                    )
                    row = self.db.execute(
                        "SELECT payload FROM research_query_checkpoints "
                        "WHERE claim_id=? AND query_identity=?",
                        (claim_id, identity),
                    ).fetchone()
                    if row is None:
                        raise EngineError("A completed search checkpoint is missing.")
                    for rank, raw in enumerate(json.loads(row["payload"])):
                        publication = Publication.model_validate(raw)
                        self.db.execute(
                            "INSERT OR IGNORE INTO publications VALUES (?)", (publication.id,)
                        )
                        self.db.execute(
                            "INSERT OR IGNORE INTO search_hits VALUES (?, ?, ?, ?, ?)",
                            (
                                claim_id,
                                query["ordinal"],
                                rank,
                                publication.id,
                                publication.model_dump_json(),
                            ),
                        )
                run_id = f"legacy-{claim_id}"
                research_run = self.db.execute(
                    "SELECT * FROM research_runs WHERE claim_id=?", (claim_id,)
                ).fetchone()
                self.db.execute(
                    "INSERT OR IGNORE INTO research_rounds "
                    "VALUES (?, ?, 1, ?, ?, ?, ?, ?, 'pending')",
                    (
                        run_id,
                        claim_id,
                        self._claim(claim_id).model_dump_json(),
                        research_run["question"],
                        research_run["provider"],
                        research_run["reasoner"],
                        research_run["searched_at"],
                    ),
                )
                for query in queries:
                    self.db.execute(
                        "INSERT OR IGNORE INTO research_round_queries VALUES (?, ?, ?, ?, ?)",
                        (
                            run_id,
                            query["ordinal"],
                            query["intent"],
                            query["query"],
                            research_run["searched_at"],
                        ),
                    )
                    for hit in self.db.execute(
                        "SELECT rank,publication_id,payload FROM search_hits "
                        "WHERE claim_id=? AND ordinal=? ORDER BY rank",
                        (claim_id, query["ordinal"]),
                    ):
                        self.db.execute(
                            "INSERT OR IGNORE INTO research_round_hits VALUES (?, ?, ?, ?, ?)",
                            (
                                run_id,
                                query["ordinal"],
                                hit["rank"],
                                hit["publication_id"],
                                hit["payload"],
                            ),
                        )
                self.store.enqueue("evaluate", claim_id)

        identity = f"{self._model_identity()}; {self.literature.identity}"
        self.store.run_resumable("research", claim_id, action, identity)

    @staticmethod
    def _research_context(draft: ClaimDraft) -> dict:
        return draft.model_dump(
            mode="json",
            include={
                "statement",
                "kind",
                "population",
                "conditions",
                "intervention",
                "dosage",
                "outcome",
                "comparator",
                "time_horizon",
            },
        )

    def _candidates(self, claim_id: str) -> list[Publication]:
        rows = self.db.execute(
            "SELECT payload FROM search_hits WHERE claim_id=? ORDER BY rank,ordinal", (claim_id,)
        )
        by_id: dict[str, Publication] = {}
        for row in rows:
            publication = Publication.model_validate_json(row["payload"])
            previous = by_id.get(publication.id)
            if (
                previous is None
                or publication.retracted
                or (not previous.retracted and not previous.abstract and publication.abstract)
            ):
                by_id[publication.id] = publication
        # Quarantine every hit sharing a DOI with a record flagged as retracted.
        retracted_dois = {p.doi.casefold() for p in by_id.values() if p.doi and p.retracted}
        candidates = []
        seen_dois = set()
        for publication in by_id.values():
            if publication.doi:
                key = publication.doi.casefold()
                if key in seen_dois:
                    continue
                seen_dois.add(key)
                if key in retracted_dois and not publication.retracted:
                    publication = publication.model_copy(update={"retracted": True})
            candidates.append(publication)
        return candidates

    def _appraise(self, draft: ClaimDraft, item: Publication) -> Appraisal:
        result = self._generate(
            Appraisal,
            prompts.APPRAISE,
            {
                "claim": self._research_context(draft),
                "abstract": item.abstract,
            },
        )
        if result.quote is not None and (
            not result.quote.strip() or result.quote not in (item.abstract or "")
        ):
            raise EngineError("Appraisal quote was not present in the retrieved abstract.")
        if result.stance != Stance.UNCLEAR and (not result.relevant or not result.quote):
            raise EngineError(
                "Directional appraisal requires relevance and a literal abstract quote."
            )
        return result

    def evaluate(self, claim_id: str) -> None:
        def action() -> None:
            draft = self._claim(claim_id)
            run = self.db.execute(
                "SELECT id FROM research_rounds WHERE claim_id=? ORDER BY ordinal DESC LIMIT 1",
                (claim_id,),
            ).fetchone()
            existing = self.db.execute(
                "SELECT 1 FROM evaluations WHERE claim_id=? AND research_run_id IS ? "
                "ORDER BY version DESC LIMIT 1",
                (claim_id, run["id"] if run else None),
            ).fetchone()
            if existing:
                with self.store.transaction():
                    self.store.record_attempt("evaluate", claim_id, None, self._model_identity())
                return
            candidates = self._candidates(claim_id)
            appraisals: dict[str, Appraisal] = {}
            rows = []
            for item in candidates:
                appraisal = None
                if item.retracted:
                    exclusion = "Retracted or a retraction-related record in provider metadata."
                elif not item.abstract:
                    exclusion = "No abstract was available."
                elif len(appraisals) >= self.settings.max_appraisals:
                    exclusion = "Configured appraisal limit reached."
                else:
                    input_identity = digest(
                        json.dumps(
                            [
                                draft.model_dump(mode="json"),
                                item.model_dump(mode="json"),
                                self._model_identity(),
                                prompts.VERSION,
                            ],
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    )
                    checkpoint = self.db.execute(
                        "SELECT publication_identity,payload FROM appraisal_checkpoints "
                        "WHERE claim_id=? AND publication_id=?",
                        (claim_id, item.id),
                    ).fetchone()
                    if checkpoint and checkpoint["publication_identity"] != input_identity:
                        with self.store.transaction():
                            self.db.execute(
                                "DELETE FROM appraisal_checkpoints "
                                "WHERE claim_id=? AND publication_id=?",
                                (claim_id, item.id),
                            )
                        checkpoint = None
                    if checkpoint:
                        appraisal = Appraisal.model_validate_json(checkpoint["payload"])
                    else:
                        appraisal = self._appraise(draft, item)
                        with self.store.transaction():
                            self.db.execute(
                                "INSERT OR REPLACE INTO appraisal_checkpoints "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                (
                                    claim_id,
                                    item.id,
                                    input_identity,
                                    appraisal.model_dump_json(),
                                    now().isoformat(),
                                    self._model_identity(),
                                ),
                            )
                    appraisals[item.id] = appraisal
                    exclusion = None
                rows.append((item, appraisal, exclusion))
            exclusions = Counter(reason for _, _, reason in rows if reason)
            assessment = self._assessment(claim_id, draft, appraisals, exclusions)
            with self.store.transaction():
                self.db.execute(
                    "INSERT INTO evaluations(claim_id,version,payload,reasoner,research_run_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        claim_id,
                        assessment.version,
                        assessment.model_dump_json(),
                        self._model_identity(),
                        run["id"] if run else None,
                    ),
                )
                self.db.executemany(
                    "INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        (
                            claim_id,
                            assessment.version,
                            item.id,
                            item.model_dump_json(),
                            appraisal.model_dump_json() if appraisal else None,
                            exclusion,
                        )
                        for item, appraisal, exclusion in rows
                    ),
                )
                if assessment.human_review_required:
                    self.db.execute(
                        "INSERT INTO review_tasks VALUES (?, ?, 'open')",
                        (claim_id, assessment.version),
                    )
                if run:
                    self.db.execute(
                        "UPDATE research_rounds SET state='complete' WHERE id=?", (run["id"],)
                    )
                self.store.record_attempt("evaluate", claim_id, None, self._model_identity())

        self.store.run_resumable("evaluate", claim_id, action, self._model_identity())

    def refresh(self, claim_id: str) -> Evaluation:
        """Create or resume one immutable literature round for a single claim."""
        draft = self._claim(claim_id)
        row = self.db.execute(
            "SELECT * FROM research_rounds WHERE claim_id=? AND state='pending' "
            "ORDER BY ordinal DESC LIMIT 1",
            (claim_id,),
        ).fetchone()
        if row is None:
            ordinal = self.db.execute(
                "SELECT COALESCE(max(ordinal),0)+1 FROM research_rounds WHERE claim_id=?",
                (claim_id,),
            ).fetchone()[0]
            run_id = digest(
                f"{claim_id}:{ordinal}:{self._model_identity()}:{self.literature.identity}"
            )[:32]
            with self.store.transaction():
                self.db.execute(
                    "INSERT INTO research_rounds VALUES (?, ?, ?, ?, NULL, ?, ?, ?, 'pending')",
                    (
                        run_id,
                        claim_id,
                        ordinal,
                        draft.model_dump_json(),
                        self.literature.identity,
                        self._model_identity(),
                        now().isoformat(),
                    ),
                )
                self.store.enqueue("research", run_id)
            row = self.db.execute(
                "SELECT * FROM research_rounds WHERE id=?",
                (run_id,),
            ).fetchone()
        run_id = row["id"]

        def research_round() -> None:
            saved_queries = self.db.execute(
                "SELECT ordinal FROM research_round_queries WHERE run_id=?", (run_id,)
            ).fetchall()
            if not saved_queries:
                plan = (
                    self._generate(Plan, prompts.PLAN, self._research_context(draft))
                    if draft.researchable
                    else None
                )
                with self.store.transaction():
                    self.db.execute(
                        "UPDATE research_rounds SET question=? WHERE id=?",
                        (plan.question if plan else None, run_id),
                    )
                    for position, query in enumerate(plan.queries if plan else []):
                        self.db.execute(
                            "INSERT INTO research_round_queries VALUES (?, ?, ?, ?, NULL)",
                            (run_id, position, query.intent, query.text),
                        )
            queries = self.db.execute(
                "SELECT * FROM research_round_queries WHERE run_id=? ORDER BY ordinal", (run_id,)
            ).fetchall()
            for query in queries:
                if query["completed_at"]:
                    continue
                results = self.literature.search(query["query"], self.settings.results_per_query)
                publications = [
                    Publication.model_validate_json(item.model_dump_json())
                    for item in results[: self.settings.results_per_query]
                ]
                if any(
                    bool(item.fixture_id) != (self.store.mode == Mode.DEMO) for item in publications
                ):
                    raise EngineError("Publication provenance does not match the database profile.")
                with self.store.transaction():
                    for rank, publication in enumerate(publications):
                        self.db.execute(
                            "INSERT OR IGNORE INTO publications VALUES (?)", (publication.id,)
                        )
                        self.db.execute(
                            "INSERT OR IGNORE INTO research_round_hits VALUES (?, ?, ?, ?, ?)",
                            (
                                run_id,
                                query["ordinal"],
                                rank,
                                publication.id,
                                publication.model_dump_json(),
                            ),
                        )
                    self.db.execute(
                        "UPDATE research_round_queries SET completed_at=? "
                        "WHERE run_id=? AND ordinal=?",
                        (now().isoformat(), run_id, query["ordinal"]),
                    )

        research_identity = f"{self._model_identity()}; {self.literature.identity}"
        self.store.run_resumable("research", run_id, research_round, research_identity)

        def evaluate_round() -> None:
            existing = self.db.execute(
                "SELECT 1 FROM evaluations WHERE research_run_id=?",
                (run_id,),
            ).fetchone()
            if existing:
                with self.store.transaction():
                    self.db.execute(
                        "UPDATE research_rounds SET state='complete' WHERE id=?", (run_id,)
                    )
                    self.store.record_attempt("evaluate", run_id, None, self._model_identity())
                return
            hits = self.db.execute(
                "SELECT payload FROM research_round_hits WHERE run_id=? ORDER BY rank,ordinal",
                (run_id,),
            ).fetchall()
            by_id = {}
            for hit in hits:
                item = Publication.model_validate_json(hit["payload"])
                if item.id not in by_id or item.retracted:
                    by_id[item.id] = item
            items = list(by_id.values())
            flagged_dois = {item.doi.casefold() for item in items if item.doi and item.retracted}
            items = [
                item.model_copy(update={"retracted": True})
                if item.doi and item.doi.casefold() in flagged_dois
                else item
                for item in items
            ]
            appraisals = {}
            evidence_rows = []
            for item in items:
                exclusion = None
                appraisal = None
                saved = self.db.execute(
                    "SELECT appraisal,exclusion FROM research_round_appraisals "
                    "WHERE run_id=? AND publication_id=?",
                    (run_id, item.id),
                ).fetchone()
                if saved:
                    appraisal = (
                        Appraisal.model_validate_json(saved["appraisal"])
                        if saved["appraisal"]
                        else None
                    )
                    exclusion = saved["exclusion"]
                elif item.retracted:
                    exclusion = "Retracted or a retraction-related record in provider metadata."
                elif not item.abstract:
                    exclusion = "No abstract was available."
                elif len(appraisals) >= self.settings.max_appraisals:
                    exclusion = "Configured appraisal limit reached."
                else:
                    appraisal = self._appraise(draft, item)
                if not saved:
                    with self.store.transaction():
                        self.db.execute(
                            "INSERT INTO research_round_appraisals VALUES (?, ?, ?, ?, ?)",
                            (
                                run_id,
                                item.id,
                                item.model_dump_json(),
                                appraisal.model_dump_json() if appraisal else None,
                                exclusion,
                            ),
                        )
                if appraisal:
                    appraisals[item.id] = appraisal
                evidence_rows.append((item, appraisal, exclusion))

            exclusions = Counter(reason for _, _, reason in evidence_rows if reason)
            assessment = self._assessment(claim_id, draft, appraisals, exclusions)
            with self.store.transaction():
                self.db.execute(
                    "INSERT INTO evaluations(claim_id,version,payload,reasoner,research_run_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        claim_id,
                        assessment.version,
                        assessment.model_dump_json(),
                        self._model_identity(),
                        run_id,
                    ),
                )
                self.db.executemany(
                    "INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        (
                            claim_id,
                            assessment.version,
                            item.id,
                            item.model_dump_json(),
                            appraisal.model_dump_json() if appraisal else None,
                            exclusion,
                        )
                        for item, appraisal, exclusion in evidence_rows
                    ),
                )
                if assessment.human_review_required:
                    self.db.execute(
                        "INSERT INTO review_tasks VALUES (?, ?, 'open')",
                        (claim_id, assessment.version),
                    )
                self.db.execute("UPDATE research_rounds SET state='complete' WHERE id=?", (run_id,))
                self.store.record_attempt("evaluate", run_id, None, self._model_identity())

        self.store.enqueue("evaluate", run_id)
        self.store.run_resumable("evaluate", run_id, evaluate_round, self._model_identity())
        result = self.store.latest_evaluation(claim_id)
        if result is None:
            raise EngineError("Refresh did not produce an assessment.")
        return result

    def _assessment(
        self,
        claim_id: str,
        draft: ClaimDraft,
        items: dict[str, Appraisal],
        exclusions: Counter[str],
    ) -> Evaluation:
        verdict = infer_verdict(draft.researchable, items, draft.population, draft)
        relevant = {key: item for key, item in items.items() if item.relevant}
        decision_relevant = {
            key: item
            for key, item in relevant.items()
            if _appraisal_directness(draft, item) is True
        }
        previous = self.store.latest_evaluation(claim_id)
        limitations = ["Bounded search and abstract-only AI appraisal. No formal GRADE evaluation."]
        limitations.extend(
            dict.fromkeys(
                limitation for item in relevant.values() for limitation in item.limitations
            )
        )
        limitations.extend(
            f"{count} record(s) excluded. {reason}" for reason, count in sorted(exclusions.items())
        )
        directions = Counter(item.stance for item in decision_relevant.values())
        direction_labels = {
            Stance.SUPPORTS: "supporting",
            Stance.PARTIAL: "partially supporting",
            Stance.CONTRADICTS: "contradicting",
            Stance.MIXED: "mixed",
            Stance.UNCLEAR: "unclear",
        }
        conclusion = CONCLUSIONS[verdict]
        indirect = [
            key for key, item in relevant.items() if _appraisal_directness(draft, item) is False
        ]
        unknown_scope = [
            key for key, item in relevant.items() if _appraisal_directness(draft, item) is None
        ]
        if draft.population:
            conclusion += f" Assessed population: {draft.population}."
        if indirect:
            conclusion += (
                f" {len(indirect)} relevant appraisal(s) were indirect for the stated population "
                "and did not determine the verdict."
            )
        if unknown_scope:
            conclusion += (
                f" Population applicability was unknown for {len(unknown_scope)} relevant "
                "appraisal(s)."
            )
        driving_ids = list(decision_relevant)
        if driving_ids:
            conclusion += " Decision-driving evidence IDs: " + ", ".join(driving_ids) + "."
            designs = Counter(item.study_design.value for item in decision_relevant.values())
            design_summary = ", ".join(
                f"{count} {design}" for design, count in sorted(designs.items())
            )
            conclusion += f" Abstract-reported designs: {design_summary}."
        else:
            conclusion += " No appraisal met the direct-applicability checks."
        unknown_methods = [
            key
            for key, item in decision_relevant.items()
            if item.study_design == Design.UNKNOWN or not item.methodology or not item.risk_of_bias
        ]
        if unknown_methods:
            conclusion += (
                f" Methods or risk-of-bias details were unavailable for {len(unknown_methods)} "
                "decision-driving appraisal(s)."
            )
        if len(decision_relevant) > 1:
            conclusion += " Study overlap and independence were not established from abstracts."
        if directions:
            counts = ", ".join(
                f"{directions[stance]} {label}"
                for stance, label in direction_labels.items()
                if directions[stance]
            )
            conclusion += f" Relevant abstract appraisals include {counts}."
        return Evaluation(
            claim_id=claim_id,
            version=previous.version + 1 if previous else 1,
            decision_policy=DECISION_POLICY_VERSION,
            assessed_at=now(),
            verdict=verdict,
            certainty=Certainty.VERY_LOW if decision_relevant else Certainty.NOT_ASSESSED,
            conclusion=conclusion,
            supporting=[
                key
                for key, item in relevant.items()
                if item.stance in {Stance.SUPPORTS, Stance.PARTIAL}
                and _appraisal_directness(draft, item) is True
            ],
            contradicting=[
                key
                for key, item in relevant.items()
                if item.stance == Stance.CONTRADICTS and _appraisal_directness(draft, item) is True
            ],
            limitations=limitations if draft.researchable else [],
            conditions=[
                value
                for value in (
                    draft.population,
                    draft.conditions,
                    draft.intervention,
                    draft.dosage,
                    draft.comparator,
                    draft.outcome,
                    draft.time_horizon,
                )
                if value
            ],
            uncertainties=[
                "Directness, risk of bias, completeness and independence of studies "
                "require human verification."
            ]
            if draft.researchable
            else [],
            assessed_publications=list(items),
            human_review_required=True,
        )

    def process(self, source_id: str) -> None:
        self.extract(source_id)
        for claim_id in self.store.source_claims(source_id):
            self.research(claim_id)
            self.evaluate(claim_id)

    def run_pending(self, stage: Stage, action: Callable[[str], None]) -> None:
        failures = []
        for item_id in self.store.pending(stage):
            try:
                action(item_id)
            except EngineError as exc:
                failures.append(f"{item_id}: {exc}")
        if failures:
            raise EngineError("\n".join(failures))
