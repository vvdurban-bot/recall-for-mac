"""Create a task by voice: the owner dictates, Recall drafts, the owner confirms.

The microphone is captured on the server, through the same recorder as call recording, so the
macOS permission is the one Recall already asks for. Everything stays local (Whisper and the
Ollama model) and nothing is written until the owner presses «Створити» on the draft. The audio
is dropped right after recognition; the words live on as the source record of the task.
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import wave
from datetime import date
from typing import Optional

from app import state
from app.db.connection import get_db_connection
from app.services import commitments, local_llm

logger = logging.getLogger(__name__)

MAX_SECONDS = 180
SAMPLE_RATE = 16000
MODEL = "large-v3-turbo"
FALLBACK_MODEL = "large-v3"
#: Below this the microphone gave silence, which is also how a denied macOS permission looks.
SILENCE_PEAK = 200
MIN_SECONDS = 0.5

_SYSTEM = """Ти розбираєш голосову диктовку задачі українською. Поверни JSON із полями:
task — лише суть задачі одним реченням, що починається з дієслова. Прибери вступні слова («задача полягає в», «створи задачу», «треба»), напрямок і строк. Виправ очевидні помилки розпізнавання. Нічого не вигадуй.
direction — назва зі списку напрямків, якщо людина її назвала, інакше null.
due — лише фраза про строк, як її сказали («завтра», «до п'ятниці», «15 листопада»), інакше null.

Приклад 1. Диктовка: «Створи задачу в напрямку Особисте. Треба записатися до стоматолога, строк завтра.»
{"task": "Записатися до стоматолога", "direction": "Особисте", "due": "завтра"}
Приклад 2. Диктовка: «Задача така, зателефонувати в банк і уточнити ліміти до 15 листопада.»
{"task": "Зателефонувати в банк і уточнити ліміти", "direction": null, "due": "до 15 листопада"}"""


class VoiceError(Exception):
    """`code` picks the message the owner sees."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Capture:
    """One dictation at a time. A new start replaces an abandoned one."""

    def __init__(self):
        self._lock = threading.Lock()
        self._recorder = None
        self._thread: Optional[threading.Thread] = None
        self._halt = threading.Event()
        self._chunks: list[bytes] = []
        self._rate = SAMPLE_RATE
        self._channels = 1

    def start(self, make_recorder) -> None:
        with self._lock:
            self._release()
            self._chunks = []
            self._halt = threading.Event()
            self._recorder, self._rate, self._channels = make_recorder()
            self._recorder.start()
            self._thread = threading.Thread(
                target=self._drain, args=(self._recorder, self._halt, self._chunks),
                name="voice-task", daemon=True)
            self._thread.start()

    def _drain(self, recorder, halt, chunks) -> None:
        """The recorder's queue is small, so it is emptied all the time, up to the time limit."""
        deadline = time.monotonic() + MAX_SECONDS
        while not halt.is_set() and time.monotonic() < deadline:
            chunks.extend(f.data for f in recorder.drain(timeout=0.2))

    def _release(self) -> None:
        if self._recorder is None:
            return
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        recorder, self._recorder, self._thread = self._recorder, None, None
        try:
            recorder.close()
            self._chunks.extend(f.data for f in recorder.drain())
        except Exception:  # the audio we have is still good
            logger.warning("[voice_task] closing the microphone failed", exc_info=True)

    def finish(self) -> tuple[bytes, int, int]:
        with self._lock:
            if self._recorder is None:
                raise VoiceError("not_started")
            self._release()
            pcm = b"".join(self._chunks)
            self._chunks = []
            return pcm, self._rate, self._channels

    def cancel(self) -> None:
        with self._lock:
            self._release()
            self._chunks = []


_capture = _Capture()


def _open_microphone():
    from app.services.recording import mac_audio
    device = next((d for d in mac_audio.list_input_devices()
                   if d.kind == "mic" and d.is_default), None)
    if device is None:
        raise VoiceError("no_microphone")
    rate, channels = mac_audio.resolve_device_params(device.index, SAMPLE_RATE, 1)
    return mac_audio.MacRecorder(device.index, sample_rate=rate, channels=channels), rate, channels


def start() -> None:
    try:
        _capture.start(_open_microphone)
    except VoiceError:
        raise
    except Exception as e:
        logger.warning("[voice_task] the microphone did not open: %s", e)
        raise VoiceError("no_microphone") from e


def cancel() -> None:
    _capture.cancel()


def _check_audio(pcm: bytes, rate: int, channels: int) -> None:
    import numpy as np
    samples = np.frombuffer(pcm, dtype=np.int16)
    seconds = len(samples) / (rate * channels) if rate and channels else 0
    if seconds < MIN_SECONDS or int(np.abs(samples.astype(np.int32)).max()) < SILENCE_PEAK:
        raise VoiceError("silence")


def _recognize(pcm: bytes, rate: int, channels: int, names: list[str]) -> str:
    manager = getattr(state, "whisper_manager", None)
    if manager is None:
        raise VoiceError("no_speech_model")
    handle, path = tempfile.mkstemp(prefix="recall-voice-", suffix=".wav")
    os.close(handle)
    try:
        with wave.open(path, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        result = None
        for model in (MODEL, FALLBACK_MODEL):
            try:
                result = manager.transcribe_with_progress(
                    path, model_name=model, language="uk",
                    decode_options={"initial_prompt": names})
                break
            except Exception as e:
                logger.warning("[voice_task] recognition with %s failed: %s", model, e)
        if result is None:
            raise VoiceError("no_speech_model")
        return (result.get("text") or "").strip()
    finally:
        os.unlink(path)


def _directions(db_path: str) -> list:
    with get_db_connection(db_path) as conn:
        return conn.execute("SELECT id, name FROM categories ORDER BY sort_order, id").fetchall()


def draft(db_path: str, heard: str, *, today: Optional[date] = None) -> dict:
    """Words -> the fields of the form. A model failure still leaves the words as the task."""
    today = today or date.today()
    rows = _directions(db_path)
    names = [r["name"] for r in rows]
    result = {"task": heard, "category_id": None, "due": None, "due_date": None,
              "llm_failed": False}
    schema = {"type": "object", "required": ["task", "direction", "due"], "properties": {
        "task": {"type": "string"},
        "direction": {"enum": [*names, None]},
        "due": {"type": ["string", "null"]},
    }}
    try:
        data = local_llm.generate_json(
            f"Сьогодні {today.isoformat()}. Напрямки: {', '.join(names)}.\nДиктовка: «{heard}»",
            schema=schema, system=_SYSTEM, max_tokens=200, timeout=120, retries=0)["data"]
    except Exception as e:
        logger.warning("[voice_task] the local model did not draft the task: %s", e)
        result["llm_failed"] = True
        return result
    task = str(data.get("task") or "").strip() or heard
    result["task"] = task[0].upper() + task[1:]
    result["category_id"] = next((r["id"] for r in rows if r["name"] == data.get("direction")), None)
    phrase = str(data.get("due") or "").strip() or None
    result["due"] = phrase
    result["due_date"] = commitments.parse_due(phrase, today)[0] if phrase else None
    return result


def finish(db_path: str) -> dict:
    """Stop listening and return what was heard with the drafted fields."""
    pcm, rate, channels = _capture.finish()
    _check_audio(pcm, rate, channels)
    names = [r["name"] for r in _directions(db_path)]
    heard = _recognize(pcm, rate, channels, names)
    if not heard:
        raise VoiceError("silence")
    return {"heard": heard, "draft": draft(db_path, heard)}
