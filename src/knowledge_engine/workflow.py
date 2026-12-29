"""Deterministic orchestration across extraction, research, appraisal and persistence."""

import json
import unicodedata
from collections import Counter
from collections.abc import Callable
from typing import TypeVar

from pydantic import ValidationError

from . import prompts
from .config import EngineError, Settings
from .models import (
    Appraisal,
    Certainty,
    ClaimDraft,
    Contract,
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
    ]
    return digest(json.dumps([draft.researchable, *map(canonical, context)], ensure_ascii=False))


def infer_verdict(researchable: bool, appraisals: dict[str, Appraisal]) -> Verdict:
    if not researchable:
        return Verdict.NONEMPIRICAL
    stances = {item.stance for item in appraisals.values() if item.relevant}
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

        self.store.run_extraction(source_id, self._extract_segment, publish, self._model_identity())

    def _extract_segment(self, part: Segment) -> Extraction:
        result = self._generate(Extraction, prompts.EXTRACT, part.model_dump(mode="json"))
        for draft in result.claims:
            if draft.excerpt not in part.text:
                raise EngineError("Extracted excerpt was not present in the source segment.")
        return result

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
            plan = (
                self._generate(Plan, prompts.PLAN, self._research_context(draft))
                if draft.researchable
                else None
            )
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
                results = self.literature.search(query.text, self.settings.results_per_query)
                for rank, result in enumerate(results[: self.settings.results_per_query]):
                    publication = Publication.model_validate_json(result.model_dump_json())
                    if bool(publication.fixture_id) != (self.store.mode == Mode.DEMO):
                        raise EngineError(
                            "Publication provenance does not match the database profile."
                        )
                    self.db.execute(
                        "INSERT OR IGNORE INTO publications VALUES (?)", (publication.id,)
                    )
                    self.db.execute(
                        "INSERT INTO search_hits VALUES (?, ?, ?, ?, ?)",
                        (claim_id, position, rank, publication.id, publication.model_dump_json()),
                    )
            self.store.enqueue("evaluate", claim_id)

        identity = f"{self._model_identity()}; {self.literature.identity}"
        self.store.run("research", claim_id, action, identity)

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
                    appraisal = self._appraise(draft, item)
                    appraisals[item.id] = appraisal
                    exclusion = None
                rows.append((item, appraisal, exclusion))
            exclusions = Counter(reason for _, _, reason in rows if reason)
            assessment = self._assessment(claim_id, draft, appraisals, exclusions)
            self.db.execute(
                "INSERT INTO evaluations VALUES (?, ?, ?, ?)",
                (
                    claim_id,
                    assessment.version,
                    assessment.model_dump_json(),
                    self._model_identity(),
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
                    "INSERT INTO review_tasks VALUES (?, ?, 'open')", (claim_id, assessment.version)
                )

        self.store.run("evaluate", claim_id, action, self._model_identity())

    def _assessment(
        self,
        claim_id: str,
        draft: ClaimDraft,
        items: dict[str, Appraisal],
        exclusions: Counter[str],
    ) -> Evaluation:
        verdict = infer_verdict(draft.researchable, items)
        relevant = {key: item for key, item in items.items() if item.relevant}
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
        directions = Counter(item.stance for item in relevant.values())
        direction_labels = {
            Stance.SUPPORTS: "supporting",
            Stance.PARTIAL: "partially supporting",
            Stance.CONTRADICTS: "contradicting",
            Stance.MIXED: "mixed",
            Stance.UNCLEAR: "unclear",
        }
        conclusion = CONCLUSIONS[verdict]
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
            assessed_at=now(),
            verdict=verdict,
            certainty=Certainty.VERY_LOW if relevant else Certainty.NOT_ASSESSED,
            conclusion=conclusion,
            supporting=[
                key
                for key, item in relevant.items()
                if item.stance in {Stance.SUPPORTS, Stance.PARTIAL}
            ],
            contradicting=[
                key for key, item in relevant.items() if item.stance == Stance.CONTRADICTS
            ],
            limitations=limitations if draft.researchable else [],
            conditions=[
                value for value in (draft.population, draft.conditions, draft.dosage) if value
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
