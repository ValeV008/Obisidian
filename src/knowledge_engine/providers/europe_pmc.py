"""Europe PMC search over MED records, using only returned publication metadata."""

import re
from html.parser import HTMLParser

from pydantic import BaseModel, ConfigDict, ValidationError

from ..config import EngineError
from ..models import PMID, Mode, Publication
from .http import JsonHTTP


class AbstractText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_abstract(abstract: str) -> str:
    parser = AbstractText()
    parser.feed(abstract)
    parser.close()
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


class Record(BaseModel):
    model_config = ConfigDict(strict=True)
    id: PMID
    source: str
    pmid: PMID
    doi: str | None = None
    title: str
    authorString: str | None = None
    journalTitle: str | None = None
    pubYear: str | None = None
    abstractText: str | None = None
    pubTypeList: dict[str, list[str]] | None = None


class ResultList(BaseModel):
    result: list[Record]


class SearchResponse(BaseModel):
    resultList: ResultList


class EuropePMC:
    identity = "Europe PMC REST search: MED/core"
    mode = Mode.PRODUCTION

    def __init__(self, http: JsonHTTP):
        self.http = http

    def search(self, query: str, limit: int) -> list[Publication]:
        envelope = self.http.request(
            "Europe PMC",
            "GET",
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            interval=0.4,
            params={
                "query": f"({query}) AND SRC:MED",
                "format": "json",
                "resultType": "core",
                "pageSize": limit,
            },
        )
        try:
            records = SearchResponse.model_validate(envelope).resultList.result
        except ValidationError:
            raise EngineError("Europe PMC returned invalid publication metadata.") from None
        publications = []
        for record in records[:limit]:
            if record.source != "MED" or record.pmid != record.id:
                raise EngineError("Europe PMC returned a mismatched MED identifier.")
            year = record.pubYear
            types = (record.pubTypeList or {}).get("pubType", [])
            try:
                publications.append(
                    Publication(
                        pmid=record.pmid,
                        fixture_id=None,
                        doi=record.doi or None,
                        title=record.title,
                        authors=record.authorString,
                        journal=record.journalTitle,
                        year=int(year) if year and re.fullmatch(r"[1-9][0-9]{3}", year) else None,
                        abstract=plain_abstract(record.abstractText)
                        if record.abstractText
                        else None,
                        retracted=any("retract" in kind.casefold() for kind in types),
                    )
                )
            except (ValidationError, ValueError):
                raise EngineError("Europe PMC returned invalid publication metadata.") from None
        return publications
