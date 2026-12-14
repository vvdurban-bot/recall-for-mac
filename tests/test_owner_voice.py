"""The owner's voice in recorded calls (owner 2026-11-09: tasks of calls were all «third party»).

- the mic is the owner — the saved voice or the voice that talks most; a big second mic voice
  keeps its own label, small ones fold into the owner;
- mic speech while the system stream speaks is the others through the speakers: cut out;
- the stream WAVs live until the transcription, a sweep drops forgotten ones;
- the card reads the owner's lines under the owner's name.
"""
import os
import sqlite3
import time
from unittest.mock import MagicMock

from app.services.diarization_service import (
    SELF_LABEL, DiarizationResult, DiarizationService, DiarSegment, label_mic_voices,
    subtract_intervals,
)


def _res(segs, emb=None):
    return DiarizationResult(segments=[DiarSegment(a, b, s) for a, b, s in segs],
                             embeddings=emb or {})


def test_the_voice_that_talks_most_is_the_owner():
    r = _res([(0, 100, "A"), (100, 300, "B"), (300, 305, "C")])
    m = label_mic_voices(r)
    assert m["B"] == SELF_LABEL                 # 200 s
    assert m["A"] == "SPEAKER_20"               # 100 s ≥ 60 s and ≥ 15 % — a person in the room
    assert m["C"] == SELF_LABEL                 # 5 s — a split of the owner's voice


def test_the_saved_voice_wins_over_talk_time():
    r = _res([(0, 100, "A"), (100, 300, "B")], emb={"A": [1.0, 0.0], "B": [0.0, 1.0]})
    m = label_mic_voices(r, self_embedding=[0.99, 0.05])
    assert m["A"] == SELF_LABEL and m["B"] == "SPEAKER_20"


def test_unlike_saved_voice_falls_back_to_talk_time():
    r = _res([(0, 100, "A"), (100, 300, "B")], emb={"A": [1.0, 0.0], "B": [0.0, 1.0]})
    m = label_mic_voices(r, self_embedding=[0.7, 0.7])          # cos ≈ 0.71 < 0.75
    assert m["B"] == SELF_LABEL


def test_subtract_intervals():
    assert subtract_intervals((0, 10), [(2, 3), (5, 12)]) == [(0, 2), (3, 5)]
    assert subtract_intervals((0, 10), [(0.1, 9.95)]) == []      # crumbs under 0.3 s dropped


def test_mic_speech_over_remote_speech_is_cut_as_echo(tmp_path):
    mic, sys_ = tmp_path / "mic.wav", tmp_path / "system.wav"
    mic.write_bytes(b"x")
    sys_.write_bytes(b"x")
    svc = DiarizationService(hf_token="hf_fake")
    svc._import_error = None
    svc.diarize_audio = MagicMock(side_effect=[
        _res([(0, 10, "SPEAKER_00")]),                         # mic: owner + the speakers' echo
        _res([(4, 6, "SPEAKER_00")]),                          # system: the remote side
    ])
    out = svc.diarize_recording(mic, sys_)
    got = sorted((s.start, s.end, s.speaker) for s in out.segments)
    assert got == [(0, 4, SELF_LABEL), (4, 6, "SPEAKER_00"), (6, 10, SELF_LABEL)]


def test_stream_wavs_dropped_and_stale_ones_swept(tmp_path):
    from app.services.recording.finalize import drop_stream_wavs, sweep_stale_wavs
    a, b = tmp_path / "rec_a", tmp_path / "rec_b"
    for d in (a, b):
        d.mkdir()
        (d / "mic.wav").write_bytes(b"x")
        (d / "system.wav").write_bytes(b"x")
        (d / "final.mp3").write_bytes(b"x")
    assert drop_stream_wavs(a) == 2 and (a / "final.mp3").exists()
    old = time.time() - 49 * 3600
    os.utime(b / "mic.wav", (old, old))
    assert sweep_stale_wavs(tmp_path) == 1                      # only the 49-hour-old one
    assert not (b / "mic.wav").exists() and (b / "system.wav").exists()


def test_card_input_names_the_owner():
    from app.services import enrichment
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE speakers (id INTEGER PRIMARY KEY, name TEXT, is_self INTEGER);
        CREATE TABLE transcription_speaker_map (transcription_id INTEGER, raw_label TEXT,
                                                speaker_id INTEGER);
        INSERT INTO speakers VALUES (1, 'Ви', 1);
        INSERT INTO transcription_speaker_map VALUES (5, 'self', 1), (5, 'SPEAKER_00', NULL);
    """)
    segs = ('[{"start":0,"end":2,"text":"Я надішлю модель","speaker":"self"},'
            '{"start":2,"end":4,"text":"Дякую","speaker":"SPEAKER_00"}]')
    text = enrichment._diarized_text_for(conn.cursor(), 5, segs, "В'ячеслав Мирошник")
    assert "В'ячеслав Мирошник: Я надішлю модель" in text
    assert "Спікер 1: Дякую" in text


def test_header_only_wavs_fall_back_to_the_mix(tmp_path, monkeypatch):
    """A re-finalize after the PCM was gone writes 44-byte WAVs: diarize the mixed file instead."""
    from app.services import diarization_service as ds
    mic, sys_ = tmp_path / "mic.wav", tmp_path / "system.wav"
    mic.write_bytes(b"x" * 44)
    sys_.write_bytes(b"x" * 44)
    svc = ds.DiarizationService(hf_token="hf_fake")
    svc._import_error = None
    svc.diarize_audio = MagicMock(return_value=_res([(0, 5, "SPEAKER_00")]))
    svc.diarize_recording = MagicMock()
    monkeypatch.setattr(ds.DiarizationService, "get_instance", staticmethod(lambda: svc))
    audio = tmp_path / "final.mp3"
    audio.write_bytes(b"mp3")
    ds.run_diarization_for_audio(audio, [{"start": 0, "end": 5, "text": "a"}], source_type="recording",
                                 recording_manifest={"streams_finalized": {
                                     "mic": {"wav_path": str(mic)}, "system": {"wav_path": str(sys_)}}})
    svc.diarize_recording.assert_not_called()
    svc.diarize_audio.assert_called_once()
