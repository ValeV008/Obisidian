import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from knowledge_engine.ingestion import LocalTranscripts
from knowledge_engine.models import ClaimDraft, Publication
from knowledge_engine.providers.demo import INTERVENTION, DemoLiterature, DemoReasoner
from knowledge_engine.workflow import fingerprint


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
    assert clips[0].text == "Alex: statement\r\ncontinued"
    assert source.transcript[clips[1].start_offset :].startswith(clips[1].text)


def test_invalid_transcript_input(tmp_path: Path):
    path = tmp_path / "source.srt"
    path.write_text("invalid", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed SRT"):
        LocalTranscripts(100).read(path)
    with pytest.raises(ValueError, match="exceeds"):
        LocalTranscripts(3).read(path)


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
