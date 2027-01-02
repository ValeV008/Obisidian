"""Local ingestion and exact source segmentation."""

import json
import re
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin
from xml.etree import ElementTree

import httpx
from pydantic import HttpUrl, TypeAdapter

from .models import CueSpan, Segment, Source, digest, now

CUE = re.compile(
    r"(?m)^[ \t]*(?:\d+[ \t]*\n)?"
    r"(?P<start>\d{2}:\d{2}:\d{2}[,.]\d{3})[ \t]+-->[ \t]+"
    r"(?P<end>\d{2}:\d{2}:\d{2}[,.]\d{3})[^\n]*\n"
    r"(?P<body>\S[^\n]*(?:\n(?![ \t]*\n)[^\n]+)*)"
)
SEGMENTATION_VERSION = "cue-window-1"
VTT_CUE = re.compile(
    r"(?m)^[ \t]*(?:[^\n]+\n)?"
    r"(?P<start>\d{2}:\d{2}:\d{2}\.\d{3})[ \t]+-->[ \t]+"
    r"(?P<end>\d{2}:\d{2}:\d{2}\.\d{3})[^\n]*\n"
    r"(?P<body>\S[^\n]*(?:\n(?![ \t]*\n)[^\n]+)*)"
)
LINE = re.compile(
    r"^(?:\[(?P<time>\d{1,2}:\d{2}(?::\d{2})?)\][ \t]*)?"
    r"(?:(?P<speaker>[^:\[\]\d\n][^:\[\]\n]{0,39}):[ \t]+)?"
)


class Ingestor(Protocol):
    def read(self, path: Path, **metadata: str | date | None) -> tuple[Source, list[Segment]]: ...


@dataclass(frozen=True)
class PodcastEpisode:
    canonical_id: str
    title: str
    url: str
    author: str | None
    published: date | None
    transcript_url: str | None
    transcript_type: str | None


class _FeedLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.feed_href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() != "link":
            return
        values = {key.casefold(): value for key, value in attrs}
        rel = set((values.get("rel") or "").casefold().split())
        kind = (values.get("type") or "").casefold()
        if "alternate" in rel and "rss" in kind and values.get("href"):
            self.feed_href = values["href"]


class PodcastRSS:
    """Small RSS/Podcasting 2.0 adapter; it only follows transcript links in the feed."""

    def __init__(self, client: httpx.Client, max_bytes: int):
        self.client = client
        self.max_bytes = max_bytes

    def _read_url(self, url: str) -> tuple[bytes, str]:
        payload = bytearray()
        with self.client.stream("GET", url) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            for chunk in response.iter_bytes(chunk_size=65536):
                payload.extend(chunk)
                if len(payload) > self.max_bytes:
                    raise ValueError(f"Podcast response exceeds {self.max_bytes} bytes")
        return bytes(payload), content_type

    def episode(self, feed_url: str, episode_url: str | None = None) -> PodcastEpisode:
        TypeAdapter(HttpUrl).validate_python(feed_url)
        payload, content_type = self._read_url(feed_url)
        content_type = content_type.casefold()
        if "html" in content_type or not payload.lstrip().startswith(b"<"):
            page_url = episode_url or feed_url
            parser = _FeedLinkParser()
            parser.feed(payload.decode("utf-8", errors="replace"))
            if not parser.feed_href:
                raise ValueError("Episode page does not advertise an RSS feed")
            feed_url = urljoin(page_url, parser.feed_href)
            TypeAdapter(HttpUrl).validate_python(feed_url)
            episode_url = episode_url or page_url
            payload, _ = self._read_url(feed_url)
        root = ElementTree.fromstring(payload)
        items = root.findall(".//item")
        if not items:
            raise ValueError("RSS feed contains no episodes")
        selected = None
        for item in items:
            link_value = (item.findtext("link") or "").strip()
            guid = (item.findtext("guid") or "").strip()
            enclosure = item.find("enclosure")
            candidates = {link_value, guid}
            if enclosure is not None:
                candidates.add(enclosure.attrib.get("url", ""))
            if episode_url is None or episode_url in candidates:
                selected = item
                break
        if selected is None:
            raise ValueError("Episode URL was not found in the supplied RSS feed")
        link_value = (selected.findtext("link") or "").strip()
        guid = (selected.findtext("guid") or "").strip()
        canonical_url = link_value or (
            guid if guid.startswith(("http://", "https://")) else feed_url
        )
        TypeAdapter(HttpUrl).validate_python(canonical_url)
        transcript = next(
            (
                child
                for child in selected.iter()
                if child.tag.rsplit("}", 1)[-1].casefold() == "transcript"
                and child.attrib.get("url")
            ),
            None,
        )
        published_text = selected.findtext("pubDate")
        try:
            published = parsedate_to_datetime(published_text).date() if published_text else None
        except (TypeError, ValueError, OverflowError):
            published = None
        author = None
        for child in selected.iter():
            if child.tag.rsplit("}", 1)[-1].casefold() in {"author", "creator"}:
                author = (child.text or "").strip() or None
                if author:
                    break
        return PodcastEpisode(
            canonical_id=f"podcast:{guid or canonical_url}",
            title=(selected.findtext("title") or "Podcast episode").strip(),
            url=canonical_url,
            author=author,
            published=published,
            transcript_url=transcript.attrib.get("url") if transcript is not None else None,
            transcript_type=transcript.attrib.get("type") if transcript is not None else None,
        )

    def fetch_transcript(self, episode: PodcastEpisode) -> tuple[bytes, str]:
        if not episode.transcript_url:
            raise ValueError("Episode does not publish a transcript URL")
        TypeAdapter(HttpUrl).validate_python(episode.transcript_url)
        payload, content_type = self._read_url(episode.transcript_url)
        kind = (episode.transcript_type or content_type).casefold()
        suffix = (
            ".vtt" if "vtt" in kind else ".srt" if "subrip" in kind or "srt" in kind else ".txt"
        )
        return payload, suffix


def blocks(text: str, suffix: str) -> Iterator[tuple[int, str, str | None, str | None]]:
    if suffix in {".srt", ".vtt"}:
        cue_pattern = VTT_CUE if suffix == ".vtt" else CUE
        previous_end = 0
        for match in cue_pattern.finditer(text):
            spacer = text[previous_end : match.start()].strip()
            if spacer and not (suffix == ".vtt" and previous_end == 0 and spacer == "WEBVTT"):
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
    if suffix in {".srt", ".vtt"}:
        cues = []
        for offset, body, start, end in blocks(text, suffix):
            match = LINE.match(body)
            assert match is not None
            speaker = match["speaker"]
            if len(body) <= 1800:
                cues.append((offset, body, start, end, speaker))
                continue
            cursor = 0
            while cursor < len(body):
                stop = min(cursor + 1800, len(body))
                if stop < len(body):
                    boundary = max(
                        body.rfind(". ", cursor, stop),
                        body.rfind("? ", cursor, stop),
                        body.rfind("! ", cursor, stop),
                        body.rfind(" ", cursor, stop),
                    )
                    if boundary > cursor + 900:
                        stop = boundary + 1
                cues.append((offset + cursor, body[cursor:stop], start, end, speaker))
                cursor = stop

        groups = []
        current = []
        current_length = 0
        for cue in cues:
            offset, body, start, end, speaker = cue
            previous = current[-1] if current else None
            speaker_changed = previous is not None and previous[4] != speaker
            sentence_ended = previous is not None and bool(
                re.search(r"[.!?][\"')\]]*$", previous[1].rstrip())
            )
            if current and (
                speaker_changed or sentence_ended or current_length + len(body) + 1 > 1800
            ):
                groups.append(current)
                current = []
                current_length = 0
            current.append(cue)
            current_length += len(body) + 1
        if current:
            groups.append(current)

        segments = []
        prior_cue = None
        for group in groups:
            contextual = [*([prior_cue] if prior_cue else []), *group]
            pieces = []
            source_map = []
            cursor = 0
            for position, cue in enumerate(contextual):
                offset, body, start, end, speaker = cue
                if position:
                    pieces.append("\n")
                    cursor += 1
                pieces.append(body)
                source_map.append(
                    CueSpan(
                        analysis_start=cursor,
                        analysis_end=cursor + len(body),
                        source_start=offset,
                        source_end=offset + len(body),
                        timestamp=start,
                        end_timestamp=end,
                        speaker=speaker,
                        owned=cue is not prior_cue,
                    )
                )
                cursor += len(body)
            text = "".join(pieces)
            owners = [span for span in source_map if span.owned]
            speakers = {span.speaker for span in owners}
            segments.append(
                Segment(
                    index=len(segments),
                    start_offset=min(span.source_start for span in owners),
                    text=text,
                    timestamp=owners[0].timestamp,
                    end_timestamp=owners[-1].end_timestamp,
                    speaker=next(iter(speakers)) if len(speakers) == 1 else None,
                    source_map=source_map,
                )
            )
            prior_cue = group[-1]
        return segments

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
                    source_map=[
                        CueSpan(
                            analysis_start=0,
                            analysis_end=len(body[position : position + 2000]),
                            source_start=offset + position,
                            source_end=offset + min(position + 2000, len(body)),
                            timestamp=timestamp,
                            end_timestamp=end,
                            speaker=speaker,
                        )
                    ],
                )
            )
    return segments


class LocalTranscripts:
    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes

    def read(self, path: Path, **metadata: str | date | None) -> tuple[Source, list[Segment]]:
        path = path.resolve(strict=True)
        suffix = path.suffix.lower()
        if suffix not in {".txt", ".md", ".srt", ".vtt"} or not path.is_file():
            raise ValueError("Expected a local .txt, .md, .srt or .vtt transcript file")
        with path.open("rb") as stream:
            raw = stream.read(self.max_bytes + 1)
        if len(raw) > self.max_bytes:
            raise ValueError(f"Transcript exceeds {self.max_bytes} bytes")
        transcript = raw.decode("utf-8-sig")
        url = metadata.get("url")
        if url is not None:
            TypeAdapter(HttpUrl).validate_python(url)
        title = metadata.get("title") or path.stem
        canonical_id = metadata.get("canonical_id")
        identity = [
            canonical_id or path.as_uri(),
            title,
            url,
            metadata.get("author"),
            metadata.get("published"),
        ]
        source = Source(
            id=(
                digest(str(canonical_id))
                if canonical_id
                else digest(json.dumps(identity, default=str) + "\n" + transcript)
            )[:32],
            locator=metadata.get("locator") or path.as_uri(),
            title=title,
            canonical_id=canonical_id,
            transcript=transcript,
            ingested_at=now(),
            url=url,
            author=metadata.get("author"),
            published=metadata.get("published"),
            transcript_origin=metadata.get("transcript_origin") or path.as_uri(),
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
            if suffix in {".srt", ".vtt"}:
                source_map = [
                    span.model_copy(
                        update={
                            "source_start": span.source_start
                            + bisect_left(removed, span.source_start),
                            "source_end": span.source_end + bisect_left(removed, span.source_end),
                        }
                    )
                    for span in entry.source_map
                ]
                segments.append(
                    entry.model_copy(update={"start_offset": start, "source_map": source_map})
                )
                continue
            end += bisect_left(removed, end)
            segments.append(
                entry.model_copy(
                    update={
                        "start_offset": start,
                        "text": transcript[start:end],
                        "source_map": [
                            span.model_copy(
                                update={
                                    "source_start": span.source_start
                                    + bisect_left(removed, span.source_start),
                                    "source_end": span.source_end
                                    + bisect_left(removed, span.source_end),
                                }
                            )
                            for span in entry.source_map
                        ],
                    }
                )
            )
        if not segments:
            raise ValueError("Transcript is empty")
        return source, segments
