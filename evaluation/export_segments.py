"""Spec 006 AC-1.2: transcribe the evaluation recordings once and save the segments (plan
section 2.2).

    python -m evaluation.export_segments      (from the repo root; needs ffmpeg)

Reads the recordings listed in evaluation/questions.json, runs Whisper once per recording and
mode, and writes evaluation/segments/<recording>.<mode>.json. Run it by hand, and again only
if the Whisper model or the recordings change: it overwrites the files.
"""
import json
from pathlib import Path

from app.main import LOAD_MODEL, es_segmento_valido, load_whisper_model, to_stored_segments

EVALUATION_DIR = Path(__file__).parent

# The Whisper options of each mode (AC-1.5). "auto" is the API's own call since ADR 0009;
# before it was "es".
MODES = {
    "es": {"language": "es"},
    "translate": {"task": "translate"},   # the text comes out in English
    "auto": {"language": None},           # Whisper detects the language
}


def export_recording(model, path: str, recording_id: str, mode: str) -> dict:
    """Transcribe one recording in one mode. The segments are in the form /upload stores.

    The list below repeats the loop of transcription_worker() in app/main.py, which can't be
    imported on its own; test_auto_mode_equals_what_the_api_stores fails if they differ.
    `language` is the one spoken in the audio according to Whisper: in "translate" mode the
    text is English anyway.
    """
    result = model.transcribe(path, verbose=False, **MODES[mode])
    segments = [{"start": f"{segment['start']:.2f}",
                 "end": f"{segment['end']:.2f}",
                 "text": segment["text"].strip() if es_segmento_valido(segment) else "..."}
                for segment in result["segments"]]
    return {"recording": recording_id, "mode": mode, "whisper_model": LOAD_MODEL,
            "language": result["language"], "segments": to_stored_segments(segments)}


def export_all(folder: Path, model) -> None:
    """Write folder/segments/<recording>.<mode>.json for every recording of
    folder/questions.json. Checks first that every audio file exists."""
    answer_key = json.loads((folder / "questions.json").read_text(encoding="utf-8"))
    recordings = {r["id"]: folder / r["file"] for r in answer_key["recordings"]}
    missing = [str(path) for path in recordings.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Recordings not found: {', '.join(missing)}")

    output_dir = folder / "segments"
    output_dir.mkdir(exist_ok=True)
    for recording_id, path in recordings.items():
        for mode in MODES:
            exported = export_recording(model, str(path), recording_id, mode)
            output = output_dir / f"{recording_id}.{mode}.json"
            # ensure_ascii=False keeps the accents readable in the file and in git diffs.
            output.write_text(json.dumps(exported, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8", newline="\n")
            print(f"{output.name}: {len(exported['segments'])} segments, "
                  f"language {exported['language']}")


if __name__ == "__main__":
    export_all(EVALUATION_DIR, load_whisper_model())
