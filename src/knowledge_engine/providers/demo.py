"""Scripted offline providers for the bundled fictional scenario."""

import json
from importlib.resources import files

from ..config import EngineError
from ..models import (
    Appraisal,
    Contract,
    Design,
    Extraction,
    Mode,
    Plan,
    Publication,
    Stance,
)

INTERVENTION = "Alternating amber desk lights improves symbol sorting accuracy in adults."
OPINION = "I prefer amber desk lights."


class DemoReasoner:
    identity = "synthetic fixture reasoner v1"

    def generate[T: Contract](self, contract: type[T], instruction: str, data: dict) -> T:
        if contract is Extraction:
            result = self._extract(data["text"])
        elif contract is Plan:
            result = {
                "question": "Do alternating amber desk lights affect symbol sorting in adults?",
                "queries": [
                    {"intent": "neutral", "text": "amber AND lighting AND symbol sorting"},
                    {"intent": "supporting", "text": "amber AND lighting AND improved accuracy"},
                    {"intent": "contradicting", "text": "amber AND lighting AND reduced accuracy"},
                ],
            }
        elif contract is Appraisal:
            result = self._appraise(data["abstract"])
        else:
            raise EngineError("Unknown demo reasoner contract.")
        return contract.model_validate_json(json.dumps(result))

    @staticmethod
    def _extract(segment: str) -> dict:
        if INTERVENTION in segment:
            original = INTERVENTION
            intervention = "alternating amber desk lights"
            population = "adults"
            outcome = "symbol sorting accuracy"
            problems = ["symbol sorting errors"]
            kind = "proposed_solution"
        elif OPINION in segment:
            original = OPINION
            intervention = population = outcome = None
            problems = []
            kind = "opinion"
        else:
            raise EngineError("Demo is scripted for examples/synthetic-transcript.txt.")
        return {
            "claims": [
                {
                    "original": original,
                    "excerpt": original,
                    "statement": original,
                    "kind": kind,
                    "topics": ["desk lighting"],
                    "problems": problems,
                    "population": population,
                    "conditions": None,
                    "intervention": intervention,
                    "dosage": None,
                    "outcome": outcome,
                    "empirical": kind != "opinion",
                }
            ]
        }

    @staticmethod
    def _appraise(abstract: str) -> dict:
        positive = "improved" in abstract
        quote = abstract.split(". ")[-1]
        return {
            "relevant": True,
            "stance": Stance.SUPPORTS if positive else Stance.CONTRADICTS,
            "quote": quote,
            "study_design": Design.RCT,
            "sample_size": 40 if positive else 50,
            "population": "adults",
            "methodology": "Fictional randomized experiment",
            "intervention": "alternating amber desk lights",
            "comparator": "steady desk lights",
            "outcomes": "symbol sorting accuracy",
            "effect_size": "+4 percentage points" if positive else "-3 percentage points",
            "uncertainty": None,
            "risk_of_bias": None,
            "conflicts_of_interest": None,
            "limitations": ["Fictional abstract with limited methodological detail."],
        }


class DemoLiterature:
    mode = Mode.DEMO
    identity = "synthetic publication fixtures v1"

    def __init__(self):
        raw = (
            files("knowledge_engine")
            .joinpath("fixtures/synthetic_publications.json")
            .read_text(encoding="utf-8")
        )
        self.publications = [Publication.model_validate(item) for item in json.loads(raw)]

    def search(self, query: str, limit: int) -> list[Publication]:
        if "reduced" in query:
            return self.publications[1:2][:limit]
        if "improved" in query:
            return self.publications[:1][:limit]
        return self.publications[:limit]
