"""Spec 006 AC-1.2: exporting the Whisper segments of the evaluation recordings (plan
section 2.2).

Whisper is faked, so no model, no ffmpeg and no Docker: these tests check what the script
asks Whisper for and what it writes. The real run is by hand (AC-1.6).
"""
import json
from queue import Queue

import pytest

import app.main as main
from evaluation.export_segments import MODES, export_all, export_recording


def raw_segment(start, end, text, no_speech_prob=0.1):
    """Supports spec 006 AC-1.2: one segment with the fields of Whisper's output the API
    reads."""
    return {"start": start, "end": end, "text": text, "no_speech_prob": no_speech_prob,
            "avg_logprob": -0.3, "compression_ratio": 1.2}


# Spaces around the text, times with more than two decimals, and a segment the API's filter
# rejects (probably no speech).
RAW_SEGMENTS = [raw_segment(0.0, 2.4049999, " El miércoles hay reunión. "),
                raw_segment(2.4049999, 5.0, " Gracias por ver el vídeo.", no_speech_prob=0.9),
                raw_segment(5.0, 7.126, " A las diez.")]


class FakeWhisper:
    """Supports spec 006 AC-1.2: returns RAW_SEGMENTS and keeps the arguments of each call.
    Like Whisper, it reports the language it was given, or the one it detected ("es")."""

    def __init__(self):
        self.calls = []

    def transcribe(self, path, **options):
        self.calls.append((path, options))
        return {"segments": RAW_SEGMENTS, "language": options.get("language") or "es"}


@pytest.fixture
def folder(tmp_path):
    """Supports spec 006 AC-1.2: an evaluation folder with two (empty) recordings."""
    recordings = [{"id": "r1", "file": "recordings/r1.mp3", "language": "es"},
                  {"id": "r2", "file": "recordings/r2.mp3", "language": "en"}]
    (tmp_path / "recordings").mkdir()
    for recording in recordings:
        (tmp_path / recording["file"]).touch()
    (tmp_path / "questions.json").write_text(
        json.dumps({"recordings": recordings, "questions": []}), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("mode, options", [
    ("es", {"language": "es"}),
    ("translate", {"task": "translate"}),
    ("auto", {"language": None}),
])
def test_whisper_options_of_each_mode(mode, options):
    """Spec 006 AC-1.2, AC-1.5: each mode asks Whisper for what the plan says."""
    model = FakeWhisper()

    export_recording(model, "r1.mp3", "r1", mode)

    assert model.calls == [("r1.mp3", {"verbose": False, **options})]


def test_auto_mode_equals_what_the_api_stores(monkeypatch):
    """Spec 006 AC-1.2: in auto mode the script calls Whisper as the API does and exports
    the segments /upload would store. The API's own worker runs here on the same raw segments, so
    this fails if one of the two changes without the other."""
    queue, response = Queue(), Queue()
    monkeypatch.setattr(main, "transcription_queue", queue)
    queue.put(("r1.mp3", response))
    queue.put(None)   # stops the worker after one file
    api_model, script_model = FakeWhisper(), FakeWhisper()
    main.transcription_worker(api_model)
    stored = main.to_stored_segments(response.get_nowait())

    exported = export_recording(script_model, "r1.mp3", "r1", "auto")

    assert exported["segments"] == stored
    assert script_model.calls == api_model.calls


def test_one_file_per_recording_and_mode(folder):
    """Spec 006 AC-1.2: Whisper runs once per recording and mode, and each run is one JSON
    file with the fields of plan section 2.2."""
    model = FakeWhisper()

    export_all(folder, model)

    written = {path.name for path in (folder / "segments").iterdir()}
    assert written == {f"{r}.{mode}.json" for r in ("r1", "r2") for mode in MODES}
    assert len(model.calls) == 6
    text = (folder / "segments" / "r2.auto.json").read_text(encoding="utf-8")
    assert json.loads(text) == {
        "recording": "r2", "mode": "auto", "whisper_model": "tiny", "language": "es",
        "segments": [{"start": 0.0, "end": 2.4, "text": "El miércoles hay reunión."},
                     {"start": 2.4, "end": 5.0, "text": "..."},
                     {"start": 5.0, "end": 7.13, "text": "A las diez."}]}
    assert "miércoles" in text   # readable in a diff, not "mi\u00e9rcoles"


def test_missing_recording_stops_before_whisper_runs(folder):
    """Spec 006 AC-1.2: a file name in questions.json that doesn't exist is reported by name
    before any transcription, so a typo doesn't cost a run or leave half of the files."""
    (folder / "recordings" / "r2.mp3").unlink()
    model = FakeWhisper()

    with pytest.raises(FileNotFoundError, match="r2.mp3"):
        export_all(folder, model)

    assert model.calls == []
    assert not (folder / "segments").exists()
