"""Local ingestion and exact source segmentation."""

import json
import re
from bisect import bisect_left
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Protocol

from pydantic import HttpUrl, TypeAdapter

from .models import Segment, Source, digest, now

CUE = re.compile(
    r"(?m)^[ \t]*(?:\d+[ \t]*\n)?"
    r"(?P<start>\d{2}:\d{2}:\d{2}[,.]\d{3})[ \t]+-->[ \t]+"
    r"(?P<end>\d{2}:\d{2}:\d{2}[,.]\d{3})[^\n]*\n"
    r"(?P<body>\S[^\n]*(?:\n(?![ \t]*\n)[^\n]+)*)"
)
LINE = re.compile(
    r"^(?:\[(?P<time>\d{1,2}:\d{2}(?::\d{2})?)\][ \t]*)?"
    r"(?:(?P<speaker>[^:\[\]\d\n][^:\[\]\n]{0,39}):[ \t]+)?"
)


class Ingestor(Protocol):
    def read(self, path: Path, **metadata: str | date | None) -> tuple[Source, list[Segment]]: ...


def blocks(text: str, suffix: str) -> Iterator[tuple[int, str, str | None, str | None]]:
    if suffix == ".srt":
        previous_end = 0
        for match in CUE.finditer(text):
            if text[previous_end : match.start()].strip():
                raise ValueError("Malformed SRT subtitle block")
            previous_end = match.end()
            yield match.start("body"), match["body"], match["start"], match["end"]
        if not previous_end or text[previous_end:].strip():
            raise ValueError("Malformed SRT subtitle block")
        return

    for match in re.finditer(r"[^\n]+", text):
        if match[0].strip():
            yield match.start(), match[0], None, None


def segment(text: str, suffix: str) -> list[Segment]:
    segments = []
    for offset, body, start, end in blocks(text, suffix):
        match = LINE.match(body)
        assert match is not None
        timestamp = start or match["time"]
        speaker = match["speaker"] if timestamp else None
        # Keep the complete speaker-prefixed source span available for citation.
        for position in range(0, len(body), 2000):
            segments.append(
                Segment(
                    index=len(segments),
                    start_offset=offset + position,
                    text=body[position : position + 2000],
                    timestamp=timestamp,
                    end_timestamp=end,
                    speaker=speaker,
                )
            )
    return segments


class LocalTranscripts:
    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes

    def read(self, path: Path, **metadata: str | date | None) -> tuple[Source, list[Segment]]:
        path = path.resolve(strict=True)
        suffix = path.suffix.lower()
        if suffix not in {".txt", ".md", ".srt"} or not path.is_file():
            raise ValueError("Expected a local .txt, .md or .srt transcript file")
        with path.open("rb") as stream:
            raw = stream.read(self.max_bytes + 1)
        if len(raw) > self.max_bytes:
            raise ValueError(f"Transcript exceeds {self.max_bytes} bytes")
        transcript = raw.decode("utf-8-sig")
        url = metadata.get("url")
        if url is not None:
            TypeAdapter(HttpUrl).validate_python(url)
        title = metadata.get("title") or path.stem
        identity = [path.as_uri(), title, url, metadata.get("author"), metadata.get("published")]
        source = Source(
            id=digest(json.dumps(identity, default=str) + "\n" + transcript)[:32],
            locator=path.as_uri(),
            title=title,
            transcript=transcript,
            ingested_at=now(),
            url=url,
            author=metadata.get("author"),
            published=metadata.get("published"),
        )
        # Normalize newline handling in the parser while retaining exact original offsets.
        removed = [
            match.start() - index for index, match in enumerate(re.finditer(r"\r\n", transcript))
        ]
        parse_text = re.sub(r"\r\n?", "\n", transcript)
        segments = []
        for entry in segment(parse_text, suffix):
            start = entry.start_offset
            end = start + len(entry.text)
            start += bisect_left(removed, start)
            end += bisect_left(removed, end)
            segments.append(
                entry.model_copy(
                    update={
                        "start_offset": start,
                        "text": transcript[start:end],
                    }
                )
            )
        if not segments:
            raise ValueError("Transcript is empty")
        return source, segments
