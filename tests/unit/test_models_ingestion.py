import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from knowledge_engine.ingestion import LocalTranscripts, PodcastRSS
from knowledge_engine.models import Appraisal, ClaimDraft, Publication, Verdict
from knowledge_engine.providers.demo import INTERVENTION, DemoLiterature, DemoReasoner
from knowledge_engine.workflow import fingerprint, infer_verdict


def test_exact_provenance_and_source_metadata(tmp_path: Path):
    path = tmp_path / "source.txt"
    original = "   \r\n[00:03] Alex: First claim.\r\n[00:15] Pat: Second claim.\r\n"
    path.write_bytes(original.encode())
    source, segments = LocalTranscripts(200).read(
        path, author="Alex and Pat", url="https://example.test/episode"
    )
    assert source.transcript == original
    assert source.author == "Alex and Pat"
    assert source.url == "https://example.test/episode"
    assert [(s.speaker, s.timestamp) for s in segments] == [("Alex", "00:03"), ("Pat", "00:15")]
    for item in segments:
        assert original[item.start_offset : item.start_offset + len(item.text)] == item.text
    repeated, _ = LocalTranscripts(200).read(
        path, author="Alex and Pat", url="https://example.test/episode"
    )
    assert repeated.id == source.id


def test_srt_preserves_timestamps_multiline_and_offsets(tmp_path: Path):
    path = tmp_path / "source.srt"
    path.write_bytes(
        b"1\r\n00:00:01,000 --> 00:00:03,000\r\nAlex: statement\r\ncontinued\r\n\r\n"
        b"2\r\n00:00:04,000 --> 00:00:06,000\r\nSecond statement\r\n"
    )
    source, clips = LocalTranscripts(500).read(path)
    assert len(clips) == 2
    assert clips[0].speaker == "Alex"
    assert clips[0].timestamp == "00:00:01,000"
    assert clips[0].end_timestamp == "00:00:03,000"
    assert clips[0].text == "Alex: statement\ncontinued"
    second_owned = next(span for span in clips[1].source_map if span.owned)
    assert second_owned.timestamp == "00:00:04,000"
    assert (
        source.transcript[second_owned.source_start : second_owned.source_end] == "Second statement"
    )
    assert any(not span.owned for span in clips[1].source_map)


def test_invalid_transcript_input(tmp_path: Path):
    path = tmp_path / "source.srt"
    path.write_text("invalid", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed SRT"):
        LocalTranscripts(100).read(path)
    with pytest.raises(ValueError, match="exceeds"):
        LocalTranscripts(3).read(path)


def test_srt_context_maps_split_sentence_and_overlapping_owner(tmp_path: Path):
    path = tmp_path / "context.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nAlex: The reported\n\n"
        "2\n00:00:02,100 --> 00:00:03,000\nAlex: outcome improved.\n\n"
        "3\n00:00:04,000 --> 00:00:05,000\nPat: A separate finding.\n",
        encoding="utf-8",
    )
    source, windows = LocalTranscripts(1000).read(path)
    assert len(windows) == 2
    assert "The reported\nAlex: outcome improved." in windows[0].text
    assert [span.timestamp for span in windows[0].source_map] == ["00:00:01,000", "00:00:02,100"]
    assert windows[0].timestamp == "00:00:01,000"
    assert windows[0].end_timestamp == "00:00:03,000"
    assert windows[1].speaker == "Pat"
    assert any(not span.owned for span in windows[1].source_map)
    for window in windows:
        for span in window.source_map:
            assert source.transcript[span.source_start : span.source_end].replace("\n", " ") == (
                window.text[span.analysis_start : span.analysis_end].replace("\n", " ")
            )


def test_population_mismatch_cannot_determine_claim_verdict():
    claim = ClaimDraft.model_validate_json(
        json.dumps(DemoReasoner._extract(INTERVENTION)["claims"][0])
    )
    appraisal = Appraisal.model_validate(
        DemoReasoner._appraise(DemoLiterature().publications[0].abstract)
    )
    indirect = appraisal.model_copy(update={"population": "mice"})
    assert infer_verdict(True, {"mouse": indirect}, claim=claim) == Verdict.UNVERIFIED
    assert infer_verdict(True, {"human": appraisal}, claim=claim) == Verdict.SUPPORTED


def test_podcast_rss_reads_canonical_metadata_and_published_transcript():
    feed = b"""<rss><channel><item><guid>urn:episode:42</guid>
      <title>Episode 42</title><link>https://example.test/episodes/42</link>
      <pubDate>Tue, 02 Jan 2024 12:00:00 GMT</pubDate><itunes:author
      xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">Ada Host</itunes:author>
      <podcast:transcript xmlns:podcast="https://podcastindex.org/namespace/1.0"
      url="https://example.test/episodes/42.vtt" type="text/vtt" /></item></channel></rss>"""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feed.xml":
            return httpx.Response(
                200, content=feed, headers={"content-type": "application/rss+xml"}
            )
        return httpx.Response(200, content=b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nA claim.\n")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = PodcastRSS(client, 1000)
        episode = adapter.episode(
            "https://example.test/feed.xml", "https://example.test/episodes/42"
        )
        transcript, suffix = adapter.fetch_transcript(episode)
    assert episode.canonical_id == "podcast:urn:episode:42"
    assert episode.author == "Ada Host"
    assert episode.published.isoformat() == "2024-01-02"
    assert suffix == ".vtt"
    assert transcript.startswith(b"WEBVTT")


@pytest.mark.parametrize("pmid", ["0", "0123", "12/3", "123\n", "abc", 123])
def test_invalid_pmid(pmid):
    fixture = DemoLiterature().publications[0].model_dump()
    with pytest.raises(ValidationError):
        Publication.model_validate({**fixture, "pmid": pmid, "fixture_id": None})


def test_claim_validation_and_dose_sensitive_fingerprint():
    payload = DemoReasoner._extract(INTERVENTION)["claims"][0]
    draft = ClaimDraft.model_validate_json(json.dumps(payload))
    assert fingerprint(draft) == fingerprint(draft.model_copy(update={"topics": ["other topic"]}))
    assert fingerprint(draft.model_copy(update={"dosage": "5 mg"})) != fingerprint(
        draft.model_copy(update={"dosage": "50 mg"})
    )
    assert fingerprint(draft.model_copy(update={"population": "children"})) != fingerprint(draft)
    with pytest.raises(ValidationError, match="literal substring"):
        ClaimDraft.model_validate({**draft.model_dump(), "original": "fabricated text"})


@pytest.mark.parametrize("doi", ["http://10.1234/abc", "10.8/abc", "10.1234/a b"])
def test_invalid_doi(doi):
    fixture = DemoLiterature().publications[0].model_dump()
    with pytest.raises(ValidationError):
        Publication.model_validate({**fixture, "pmid": "123", "fixture_id": None, "doi": doi})
