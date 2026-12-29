"""Provider seams used by application services."""

from typing import Protocol

from ..models import Contract, Mode, Publication


class Reasoner(Protocol):
    identity: str

    def generate[T: Contract](self, contract: type[T], instruction: str, data: dict) -> T: ...


class Literature(Protocol):
    mode: Mode
    identity: str

    def search(self, query: str, limit: int) -> list[Publication]: ...


class Embeddings(Protocol):
    """Optional future semantic retrieval input. The MVP uses exact contextual keys."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class ClaimSimilarity(Protocol):
    def candidates(self, statement: str, limit: int) -> list[str]: ...
