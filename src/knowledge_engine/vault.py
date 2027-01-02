"""Render the SQLite knowledge graph as a set of owned Obsidian notes."""

import contextlib
import json
import os
import re
import tempfile
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from .config import EngineError
from .models import Mode, digest
from .store import Store

GENERATED = "knowledge_engine_generated: true\n"
BANNER = "**Synthetic demonstration data. All studies and findings are fictional.**\n\n"
CONCEPT_FOLDERS = {"topic": "Topics", "problem": "Problems", "solution": "Solutions"}
WIKI_TARGET = re.compile(r"(?<=\[\[)[A-Za-z0-9/-]+(?=\|)")
FILENAME = re.compile(r"[\w -]+")
WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³])", re.IGNORECASE)
ESCAPES = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        "[": "&#91;",
        "]": "&#93;",
        "|": "&#124;",
        "`": "&#96;",
        "*": "&#42;",
        "_": "&#95;",
        "~": "&#126;",
        "!": "&#33;",
        "\\": "&#92;",
        "#": "&#35;",
        "$": "&#36;",
        "%": "&#37;",
        "^": "&#94;",
    }
)


@dataclass(frozen=True)
class Note:
    path: str
    title: str
    body: str
    tag: str


@dataclass(frozen=True)
class _Placement:
    note: Note
    destination: str | None
    legacy_paths: tuple[str, ...] = ()
    conflict: str | None = None


def text(value: object) -> str:
    if value is None:
        return "Unavailable"
    return " ".join(str(value).split()).translate(ESCAPES)


def link(path: str, label: str) -> str:
    return f"[[{path}|{text(label)}]]"


def readable_stem(title: str, fallback: str) -> str:
    normalized = unicodedata.normalize("NFC", title)
    stem = " ".join(re.sub(r"[^\w -]+", " ", normalized).split())
    limit = 36
    if len(stem) > limit:
        clipped = stem[:limit]
        stem = clipped.rsplit(" ", 1)[0] if stem[limit] != " " and " " in clipped else clipped
        stem = re.sub(r"(?: (?:a|an|and|for|in|of|on|or|the|to|with))+$", "", stem, flags=re.I)
    stem = stem.strip(" -_") or fallback.capitalize()
    return f"{stem} note" if WINDOWS_DEVICE.fullmatch(stem) else stem


def listing(title: str, values: Iterable[str]) -> str:
    entries = [f"- {value}" for value in dict.fromkeys(values)]
    return f"\n## {title}\n\n" + "\n".join(entries) + "\n" if entries else ""


def citation(publication: dict) -> str:
    if publication["pmid"]:
        pmid = publication["pmid"]
        return f"[PMID {pmid}](https://pubmed.ncbi.nlm.nih.gov/{pmid}/)"
    return f"Synthetic fixture {text(publication['fixture_id'])}"


def evidence_detail(entry: dict) -> str:
    pub = entry["publication"]
    lines = [text(pub["title"]), citation(pub)]
    if not entry["appraisal"]:
        return " · ".join([*lines, text(entry["exclusion"])])
    appraisal = entry["appraisal"]
    fields = {
        "Relevance": "relevant" if appraisal["relevant"] else "not relevant",
        "Study design": appraisal["study_design"],
        "Available material": "abstract only",
        "Stance": appraisal["stance"],
        "Sample size": appraisal["sample_size"],
        "Population": appraisal["population"],
        "Methodology": appraisal["methodology"],
        "Intervention": appraisal["intervention"],
        "Comparator": appraisal["comparator"],
        "Outcomes": appraisal["outcomes"],
        "Effect size": appraisal["effect_size"],
        "Uncertainty": appraisal["uncertainty"],
        "Risk of bias": appraisal["risk_of_bias"],
        "Conflicts of interest": appraisal["conflicts_of_interest"],
        "Limitations": "; ".join(appraisal["limitations"]) or None,
        "Abstract excerpt": appraisal["quote"],
    }
    return (
        " · ".join(lines)
        + "\n\n"
        + "\n".join(f"   - **{label}** — {text(value)}" for label, value in fields.items())
    )


def render(store: Store) -> list[Note]:
    db = store.db
    notes = []
    labels: dict[str, str] = {}
    edges: dict[str, set[str]] = defaultdict(set)

    def connect(left: str, right: str) -> None:
        edges[left].add(right)
        edges[right].add(left)

    def connections(path: str, prefix: str = "") -> list[str]:
        return [
            link(target, labels[target])
            for target in sorted(edges[path])
            if target.startswith(prefix)
        ]

    sources = {
        row["id"]: json.loads(row["payload"])
        for row in db.execute("SELECT * FROM sources ORDER BY id")
    }
    for source_id, source in sources.items():
        labels[f"Sources/Transcripts/{source_id}"] = source["title"]

    concepts = {
        row["id"]: (f"{CONCEPT_FOLDERS[row['kind']]}/{row['id']}", row["label"])
        for row in db.execute("SELECT * FROM concepts ORDER BY id")
    }
    labels.update(concepts.values())
    claims = {
        row["id"]: store.claim_detail(row["id"])
        for row in db.execute("SELECT id FROM claims ORDER BY id")
    }
    labels.update({f"Claims/{key}": data["claim"]["statement"] for key, data in claims.items()})
    for row in db.execute("SELECT * FROM claim_concepts ORDER BY claim_id,concept_id"):
        connect(f"Claims/{row['claim_id']}", concepts[row["concept_id"]][0])
    for row in db.execute(
        """SELECT a.id AS left_id, b.id AS right_id FROM claims a JOIN claims b
           ON a.statement_key=b.statement_key AND a.id<b.id ORDER BY a.id,b.id"""
    ):
        connect(f"Claims/{row['left_id']}", f"Claims/{row['right_id']}")

    evidence = {}
    for claim_id, detail in claims.items():
        path = f"Claims/{claim_id}"
        draft = detail["claim"]
        for occurrence in detail["occurrences"]:
            connect(path, f"Sources/Transcripts/{occurrence['source_id']}")
        for problem in [p for p in edges[path] if p.startswith("Problems/")]:
            for solution in [s for s in edges[path] if s.startswith("Solutions/")]:
                connect(problem, solution)
        for evaluation in detail["evaluations"]:
            review = f"Reviews/{claim_id}-v{evaluation['version']}"
            labels[review] = f"Assessment v{evaluation['version']}"
            connect(path, review)
            for entry in evaluation["evidence"]:
                pub = entry["publication"]
                pub_id = f"pmid-{pub['pmid']}" if pub["pmid"] else pub["fixture_id"]
                target = f"Evidence/{pub_id}"
                labels.setdefault(target, pub["title"])
                evidence.setdefault(target, pub)
                connect(review, target)
                connect(path, target)
                for solution in [s for s in edges[path] if s.startswith("Solutions/")]:
                    connect(solution, target)
            notes.append(
                Note(
                    review,
                    f"{labels[review]} · {draft['statement']}",
                    _review_body(evaluation, draft, detail["research"], link(path, labels[path]))
                    + listing("Publication notes", connections(review, "Evidence/")),
                    "review",
                )
            )

        occurrences = []
        for item in detail["occurrences"]:
            item_path = f"Sources/Transcripts/{item['source_id']}"
            source_link = link(item_path, labels[item_path])
            span = item["provenance"]
            credit = " · ".join(
                text(span[field]) for field in ("speaker", "timestamp") if span[field]
            )
            credit = f" ({credit})" if credit else ""
            occurrences.append(f"{source_link}{credit} — {text(item['excerpt'])}")
        latest = detail["evaluations"][-1] if detail["evaluations"] else None
        status = f"{latest['verdict']} · {latest['certainty']}" if latest else "Pending"
        body = f"**Verification** — {text(status)}\n\n"
        for field in ("kind", "population", "conditions", "intervention", "dosage", "outcome"):
            body += f"- **{field.replace('_', ' ').capitalize()}** — {text(draft[field])}\n"
        if latest:
            body += f"\n{text(latest['conclusion'])}\n"
            for field in ("supporting", "contradicting"):
                targets = [f"Evidence/{item}" for item in latest[field]]
                body += listing(field.capitalize(), (link(item, labels[item]) for item in targets))
        body += listing("Source excerpts", occurrences)
        for title, prefix in (
            ("Topics", "Topics/"),
            ("Problems", "Problems/"),
            ("Proposed solutions", "Solutions/"),
            ("Related claims with matching wording", "Claims/"),
            ("Evidence records", "Evidence/"),
            ("Assessment history", "Reviews/"),
        ):
            body += listing(title, connections(path, prefix))
        notes.append(Note(path, labels[path], body, "claim"))

    for target, pub in evidence.items():
        body = f"{citation(pub)}\n\n"
        for field in ("authors", "journal", "year", "doi"):
            body += f"- **{field.upper() if field == 'doi' else field.title()}** — "
            body += f"{text(pub[field])}\n"
        if pub["retracted"]:
            body += "\nProvider metadata flags this record as retraction related.\n"
        body += listing("Abstract snapshot", [text(pub["abstract"])] if pub["abstract"] else [])
        body += listing("Claims", connections(target, "Claims/"))
        body += listing("Proposed solutions", connections(target, "Solutions/"))
        body += listing("Assessment snapshots", connections(target, "Reviews/"))
        notes.append(Note(target, labels[target], body, "evidence"))

    for path, label in concepts.values():
        folder = path.split("/")[0]
        body = (
            "Proposed intervention. Consult the linked assessments for evidence.\n"
            if folder == "Solutions"
            else ""
        )
        notes.append(
            Note(path, label, body + listing("Related notes", connections(path)), folder.lower())
        )

    for key, source in sources.items():
        path = f"Sources/Transcripts/{key}"
        body = "".join(
            f"- **{label}** — {text(source[field])}\n"
            for label, field in (
                ("Local origin", "locator"),
                ("Original URL", "url"),
                ("Author", "author"),
                ("Publication date", "published"),
                ("Ingested", "ingested_at"),
            )
        )
        body += listing("Claims", connections(path, "Claims/"))
        body += listing(
            "Transcript", (text(line) for line in source["transcript"].splitlines() if line.strip())
        )
        notes.append(Note(path, labels[path], body, "source"))

    index = "".join(
        listing(
            title, (link(note.path, note.title) for note in notes if note.path.startswith(prefix))
        )
        for title, prefix in (
            ("Topics", "Topics/"),
            ("Problems", "Problems/"),
            ("Solutions", "Solutions/"),
            ("Claims", "Claims/"),
            ("Evidence", "Evidence/"),
            ("Sources", "Sources/"),
            ("Reviews", "Reviews/"),
        )
    )
    notes.append(Note("Indexes/Knowledge", "Scientific Knowledge", index, "index"))
    return notes


def _review_body(evaluation: dict, draft: dict, research: dict | None, claim_link: str) -> str:
    body = (
        f"{claim_link}\n\n"
        f"**Original claim** — {text(draft['original'])}\n\n"
        f"**Verdict** — {evaluation['verdict']}\n\n"
        f"**Certainty** — {evaluation['certainty']}\n\n"
        f"**Assessed** — {text(evaluation['assessed_at'])}\n\n"
        f"**Appraisal service** — {text(evaluation['reasoner'])}\n\n"
        "**Human review required**\n\n"
        f"{text(evaluation['conclusion'])}\n"
    )
    if research and research["question"]:
        body += f"\n**Research question** — {text(research['question'])}\n\n"
        body += f"**Literature provider** — {text(research['provider'])}\n"
        body += f"\n**Searched** — {text(research['searched_at'])}\n"
        body += listing(
            "Search queries",
            (
                f"{text(query['intent'])} · {text(query['query'])} · {query['hits']} returned"
                for query in research["queries"]
            ),
        )
    for title, key in (
        ("Applicability", "conditions"),
        ("Limitations", "limitations"),
        ("Remaining uncertainties", "uncertainties"),
    ):
        body += listing(title, (text(item) for item in evaluation[key]))
    return body + listing(
        "Appraised and excluded records", map(evidence_detail, evaluation["evidence"])
    )


class Vault:
    def __init__(self, path: Path, store: Store):
        self.root = path.resolve()
        self.store = store
        self.marker = json.dumps(
            {
                "mode": store.mode.value,
                "database_id": store.instance_id,
            },
            sort_keys=True,
        ).encode()

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / ".knowledge-engine.json"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise EngineError("Unsafe vault ownership marker.")
        if not path.exists():
            with contextlib.suppress(FileExistsError):
                self._atomic(path, self.marker, new=True)
        if path.is_symlink() or path.read_bytes() != self.marker:
            raise EngineError("Vault belongs to a different database or profile.")

    @staticmethod
    def _atomic(target: Path, data: bytes, *, new: bool) -> None:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
            temp = Path(handle.name)
            try:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()
                if new:
                    os.link(temp, target)
                else:
                    os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)

    def _target(self, path: str, *, create: bool = False) -> Path:
        parts = PurePosixPath(path).parts
        if (
            not parts
            or any(not re.fullmatch(r"[A-Za-z0-9-]+", part) for part in parts[:-1])
            or not FILENAME.fullmatch(parts[-1])
        ):
            raise EngineError("Unsafe generated note path.")
        directory = self.root
        for part in parts[:-1]:
            directory = directory / part
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                raise EngineError(f"Unsafe vault directory {directory.relative_to(self.root)}.")
            if create:
                directory.mkdir(exist_ok=True)
        target = directory / f"{parts[-1]}.md"
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise EngineError(f"Unsafe vault target {path}.md.")
        return target

    def _owned(self, content: bytes, note_id: str) -> bool:
        header = f"---\n{GENERATED}knowledge_engine_digest: "
        if not content.startswith(header.encode()):
            return False
        try:
            signature, body = content.decode().removeprefix(header).split("\n", 1)
        except ValueError:
            return False
        owner = f"knowledge_engine_owner: {self.store.instance_id}\n"
        return body.startswith(owner + f"id: {json.dumps(note_id)}\n") and signature == digest(body)

    def _write(self, note: Note, *, path: str | None = None) -> bool:
        path = note.path if path is None else path
        target = self._target(path, create=True)
        synthetic = self.store.mode == Mode.DEMO
        banner = BANNER if synthetic else ""
        metadata = (
            f"knowledge_engine_owner: {self.store.instance_id}\n"
            f"id: {json.dumps(note.path)}\n"
            f"title: {json.dumps(note.title, ensure_ascii=False)}\n"
            f"synthetic: {str(synthetic).lower()}\n"
            f"tags: [knowledge-engine/{note.tag}]\n"
        )
        body = f"{metadata}---\n\n{banner}# {text(note.title)}\n\n{note.body.rstrip()}\n"
        header = f"---\n{GENERATED}knowledge_engine_digest: "
        updated = f"{header}{digest(body)}\n{body}".encode()
        if target.exists():
            current = target.read_bytes()
            if current == updated:
                return False
            if not self._owned(current, note.path):
                raise EngineError(f"Preserved manually authored or edited note {path}.md.")
            self._atomic(target, updated, new=False)
        else:
            try:
                self._atomic(target, updated, new=True)
            except FileExistsError:
                raise EngineError(f"Preserved newly created file {path}.md.") from None
        return True

    def _folder_notes(self, directory: Path) -> tuple[set[str], dict[str, list[str]]]:
        occupied = set()
        existing: dict[str, list[str]] = defaultdict(list)
        owner = f"knowledge_engine_owner: {self.store.instance_id}\n".encode()
        for path in sorted(directory.iterdir()) if directory.exists() else ():
            if path.suffix.casefold() != ".md":
                continue
            occupied.add(path.stem.casefold())
            if (
                path.suffix != ".md"
                or path.is_symlink()
                or not path.is_file()
                or not FILENAME.fullmatch(path.stem)
            ):
                continue
            with path.open("rb") as handle:
                header = handle.read(512)
            lines = header.splitlines(keepends=True)
            if len(lines) < 5 or lines[:2] != [b"---\n", GENERATED.encode()] or lines[3] != owner:
                continue
            if not lines[4].startswith(b"id: "):
                continue
            filename = path.relative_to(self.root).with_suffix("").as_posix()
            existing[lines[4].decode(errors="replace")].append(filename)
        return occupied, existing

    def _destination(self, note: Note, occupied: set[str]) -> str:
        folder, _, _ = note.path.rpartition("/")
        title = note.title
        if self.store.mode == Mode.DEMO and note.tag == "evidence":
            title = f"Demo - {title.removeprefix('Synthetic fixture: ')}"
        stem = readable_stem(title, note.tag)
        candidate = stem
        number = 2
        while candidate.casefold() in occupied:
            candidate = f"{stem} - {number}"
            number += 1
        occupied.add(candidate.casefold())
        return f"{folder}/{candidate}"

    def _plan_placements(self, notes: list[Note]) -> list[_Placement]:
        placements = []
        folders = {}
        reserved = defaultdict(set)
        for note in notes:
            folder, _, stem = note.path.rpartition("/")
            reserved[folder].add(stem.casefold())
        for note in notes:
            try:
                legacy = self._target(note.path)
                if note.tag == "index":
                    placements.append(_Placement(note, note.path))
                    continue
                if legacy.parent not in folders:
                    occupied, existing = self._folder_notes(legacy.parent)
                    occupied.update(reserved[note.path.rpartition("/")[0]])
                    folders[legacy.parent] = occupied, existing
                occupied, existing = folders[legacy.parent]
                previous = existing.get(f"id: {json.dumps(note.path)}\n", [])
                suffix = f" - {digest(note.path)[:12]}"
                old_paths = [path for path in previous if path.endswith(suffix)]
                if legacy.exists():
                    old_paths.append(note.path)
                current = next((path for path in previous if path not in old_paths), None)
                edited = next(
                    (
                        path
                        for path in old_paths
                        if not self._owned(self._target(path).read_bytes(), note.path)
                    ),
                    None,
                )
                if edited is not None:
                    placements.append(
                        _Placement(
                            note,
                            current or edited,
                            conflict=f"Preserved manually authored or edited note {edited}.md.",
                        )
                    )
                    continue
                placements.append(
                    _Placement(note, current or self._destination(note, occupied), tuple(old_paths))
                )
            except EngineError as exc:
                placements.append(_Placement(note, None, conflict=str(exc)))
        return placements

    def sync(self) -> tuple[int, list[str]]:
        self.initialize()
        updated = 0
        # Serialize export snapshots with stage commits from this database.
        with self.store.transaction():
            placements = self._plan_placements(render(self.store))
            destinations = {
                placement.note.path: placement.destination
                for placement in placements
                if placement.destination is not None
            }
            conflicts = [item.conflict for item in placements if item.conflict is not None]
            for placement in placements:
                if placement.conflict is not None:
                    continue
                try:
                    note = placement.note
                    body = WIKI_TARGET.sub(
                        lambda match: destinations.get(match[0], match[0]), note.body
                    )
                    updated += self._write(replace(note, body=body), path=destinations[note.path])
                except EngineError as exc:
                    conflicts.append(str(exc))

            if not conflicts:
                for placement in placements:
                    for path in placement.legacy_paths:
                        legacy = self._target(path)
                        if legacy.exists() and self._owned(
                            legacy.read_bytes(), placement.note.path
                        ):
                            legacy.unlink()
        return updated, conflicts
