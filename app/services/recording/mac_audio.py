"""macOS audio capture backend (the Mac counterpart of the WASAPI recorder).

Replaces, on ``sys.platform == 'darwin'``, the Windows-only pieces behind the same contracts:

- :func:`list_input_devices` — CoreAudio microphones (via ``sounddevice``/PortAudio) plus ONE
  synthetic ``loopback`` device «System audio» (index :data:`SYSTEM_DEVICE_INDEX`): macOS has no
  per-endpoint loopback, system sound is captured through a Core Audio process tap.
- :class:`MacRecorder` — the ``WasapiRecorder`` duck type (open/start/stop/close/drain/level/…):
  a PortAudio input stream for a microphone, or the ``recall-audio tap`` helper for system audio.
- :class:`MacTapClient` — the ``LoopbackClient`` of ``process_loopback`` (per-app include/exclude)
  on top of the same helper.
- :func:`enumerate_sessions` / :func:`enumerate_call_sessions` — the rows ``app_audio`` expects,
  built from ``recall-audio processes`` (Core Audio process objects, macOS 14.4+).

The native helper lives in ``macos/bin/recall-audio`` (built by ``macos/build.sh``); override the
path with ``RECALL_AUDIO_HELPER``. Nothing here raises at import time.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Callable, Optional

import psutil

from app.services.recording.recorder import (
    AudioFrame,
    DeviceAccessDeniedRecorderError,
    DeviceInfo,
    DeviceNotAvailableError,
    LevelMeter,
    RecorderError,
)

logger = logging.getLogger(__name__)

#: Synthetic device index for «System audio (all apps)» — never collides with PortAudio indexes.
SYSTEM_DEVICE_INDEX = 1_000_000
SYSTEM_DEVICE_NAME = 'System audio (all apps)'

_ROOT = Path(__file__).resolve().parents[3]


def helper_path() -> str:
    return os.environ.get('RECALL_AUDIO_HELPER') or str(_ROOT / 'macos' / 'bin' / 'recall-audio')


def helper_available() -> bool:
    p = helper_path()
    return os.path.isfile(p) and os.access(p, os.X_OK)


def _sd():
    import sounddevice  # lazy: PortAudio load
    return sounddevice


# ---------------------------------------------------------------- devices

def list_input_devices() -> list[DeviceInfo]:
    devices: list[DeviceInfo] = []
    try:
        sd = _sd()
        try:
            default_in = sd.default.device[0]
        except Exception:  # noqa: BLE001 — no default input is legal
            logger.debug('no default input device', exc_info=True)
            default_in = -1
        for i, info in enumerate(sd.query_devices()):
            if int(info.get('max_input_channels', 0)) <= 0:
                continue
            name = str(info.get('name', f'Device {i}'))
            # Aggregate/tap devices created by our own helper must not be offered as mics.
            if name.startswith('Recall Tap'):
                continue
            devices.append(DeviceInfo(
                index=i,
                name=name,
                channels=int(info['max_input_channels']),
                default_sample_rate=int(info.get('default_samplerate') or 48000),
                kind='mic',
                is_default=(i == default_in),
                host_api_name='CoreAudio',
            ))
    except Exception as exc:  # noqa: BLE001 — no PortAudio → only system audio
        logger.warning('CoreAudio microphone enumeration failed: %s', exc)
    if helper_available():
        devices.append(DeviceInfo(
            index=SYSTEM_DEVICE_INDEX,
            name=SYSTEM_DEVICE_NAME,
            channels=2,
            default_sample_rate=48000,
            kind='loopback',
            is_default=True,
            host_api_name='CoreAudio tap',
        ))
    else:
        logger.warning('recall-audio helper not found at %s — system audio unavailable '
                       '(run macos/build.sh)', helper_path())
    return devices


def resolve_device_params(device_index: int, requested_sample_rate: int,
                          requested_channels: int) -> tuple[int, int]:
    if device_index == SYSTEM_DEVICE_INDEX:
        if not helper_available():
            raise DeviceNotAvailableError('recall-audio helper is not built')
        # The helper resamples to whatever we ask for.
        return int(requested_sample_rate), max(1, min(int(requested_channels), 2))
    sd = _sd()
    try:
        info = sd.query_devices(device_index)
    except Exception as e:  # noqa: BLE001
        raise DeviceNotAvailableError(f'Device {device_index} not found: {e}') from e
    max_ch = int(info.get('max_input_channels', 0))
    if max_ch <= 0:
        raise DeviceNotAvailableError(f'Device {device_index} has no input channels')
    channels = min(int(requested_channels), max_ch)
    rate = int(requested_sample_rate)
    try:
        sd.check_input_settings(device=device_index, channels=channels, dtype='int16',
                                samplerate=rate)
    except Exception:  # noqa: BLE001 — unsupported rate → device default
        rate = int(info.get('default_samplerate') or 48000)
        logger.info('Sample rate %s not supported by %s — fallback to %s',
                    requested_sample_rate, info.get('name'), rate)
    return rate, channels


def microphone_consent_denied() -> bool:
    """macOS TCC gives no cheap query; a denied mic surfaces as an open error or silence."""
    return False


# ---------------------------------------------------------------- helper process

class _HelperTap:
    """One ``recall-audio tap`` child: s16le PCM on stdout, chunked into callbacks."""

    def __init__(self, mode: str, pid: int, rate: int, channels: int, chunk_frames: int = 1024):
        self.mode = mode
        self.pid = int(pid)
        self.rate = int(rate)
        self.channels = int(channels)
        self.chunk_bytes = int(chunk_frames) * self.channels * 2
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._err_thread: Optional[threading.Thread] = None
        self._stopping = False
        self._stderr_tail: list[str] = []

    def start(self, on_frame: Callable[[bytes, float], None],
              on_error: Callable[[Exception], None]) -> None:
        if not helper_available():
            raise RecorderError('recall-audio helper is not built (macos/build.sh)')
        cmd = [helper_path(), 'tap', '--mode', self.mode, '--rate', str(self.rate),
               '--channels', str(self.channels), '--owner', str(os.getpid())]
        if self.mode != 'all':
            cmd += ['--pid', str(self.pid)]
        self._stopping = False
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)

        def _read_err():
            assert self._proc is not None and self._proc.stderr is not None
            for raw in self._proc.stderr:
                line = raw.decode('utf-8', 'replace').rstrip()
                self._stderr_tail = (self._stderr_tail + [line])[-10:]
                logger.info('[recall-audio %s/%s] %s', self.mode, self.pid, line)

        def _read_out():
            assert self._proc is not None and self._proc.stdout is not None
            buf = b''
            out = self._proc.stdout
            while True:
                data = out.read(self.chunk_bytes)
                if not data:
                    break
                buf += data
                while len(buf) >= self.chunk_bytes:
                    on_frame(buf[:self.chunk_bytes], time.time())
                    buf = buf[self.chunk_bytes:]
            rc = self._proc.wait()
            if not self._stopping:
                tail = ' | '.join(self._stderr_tail[-3:])
                exc: Exception = RecorderError(f'recall-audio tap exited rc={rc}: {tail}')
                if rc == 3:
                    exc = DeviceAccessDeniedRecorderError(
                        'System audio capture denied — allow «System Audio Recording» for Recall '
                        f'in System Settings → Privacy & Security ({tail})')
                on_error(exc)

        self._err_thread = threading.Thread(target=_read_err, daemon=True, name='recall-audio-err')
        self._thread = threading.Thread(target=_read_out, daemon=True, name='recall-audio-out')
        self._err_thread.start()
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stopping = True
        p = self._proc
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except OSError:
            logger.debug('helper stdin already closed')
        try:
            p.terminate()
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.warning('recall-audio did not exit in %.1fs — killing', timeout)
            p.kill()
        except OSError:
            logger.debug('helper already gone')
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        self._proc = None


class MacTapClient:
    """``process_loopback.LoopbackClient`` for macOS (include/exclude one app tree)."""

    def __init__(self, pid: int, mode: str, rate: int, channels: int):
        if int(pid) == os.getpid() and mode == 'exclude':
            # AppAudioSource realises «all» as EXCLUDE-own-PID; the helper does that natively.
            self._tap = _HelperTap('all', 0, rate, channels)
        else:
            self._tap = _HelperTap(mode, pid, rate, channels)

    def start(self, on_frame, on_error) -> None:
        self._tap.start(on_frame, on_error)

    def stop(self) -> None:
        self._tap.stop()


def client_factory(pid: int, mode: str, rate: int, channels: int) -> MacTapClient:
    return MacTapClient(pid, mode, rate, channels)


# ---------------------------------------------------------------- recorder

class MacRecorder:
    """``WasapiRecorder`` duck type for macOS: a mic (PortAudio) or system audio (helper)."""

    def __init__(self, device_index: int, sample_rate: int = 48000, channels: int = 2,
                 chunk_frames: int = 1024, queue_max: int = 200):
        self.device_index = int(device_index)
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.chunk_frames = int(chunk_frames)
        self._queue: Queue[AudioFrame] = Queue(maxsize=queue_max)
        self._stream = None
        self._tap: Optional[_HelperTap] = None
        self._closed = False
        self._started = False
        self.level = LevelMeter(sample_rate=self.sample_rate, channels=self.channels)
        self.dropped_frames = 0
        self.total_bytes = 0
        self.last_callback_ts = 0.0
        self._callback_error: Optional[Exception] = None

    @property
    def is_system(self) -> bool:
        return self.device_index == SYSTEM_DEVICE_INDEX

    # ---------- lifecycle

    def open(self) -> None:
        if self.is_system or self._stream is not None:
            return
        sd = _sd()
        try:
            self._stream = sd.RawInputStream(
                device=self.device_index, samplerate=self.sample_rate, channels=self.channels,
                dtype='int16', blocksize=self.chunk_frames, callback=self._sd_callback)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if 'denied' in msg.lower() or 'permission' in msg.lower():
                raise DeviceAccessDeniedRecorderError(
                    f'Microphone access denied by macOS (device={self.device_index}): {e}') from e
            raise RecorderError(
                f'Failed to open CoreAudio stream (device={self.device_index}, '
                f'rate={self.sample_rate}, channels={self.channels}): {e}') from e

    def start(self) -> None:
        if self._started:
            return
        if self.is_system:
            self._tap = _HelperTap('all', 0, self.sample_rate, self.channels, self.chunk_frames)
            self._tap.start(self._push, self._on_error)
        else:
            self.open()
            self._stream.start()
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        if self._tap is not None:
            self._tap.stop()
            self._tap = None
        if self._stream is not None:
            try:
                self._stream.stop()
            except Exception as e:  # noqa: BLE001
                logger.warning('CoreAudio stream stop error: %s', e)
        self._started = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop()
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception as e:  # noqa: BLE001
                logger.warning('CoreAudio stream close error: %s', e)
            self._stream = None

    # ---------- data path

    def _sd_callback(self, indata, frames, time_info, status) -> None:
        if status:
            logger.debug('CoreAudio input status: %s', status)
        self._push(bytes(indata), time.time())

    def _push(self, data: bytes, ts: float) -> None:
        try:
            self.last_callback_ts = ts
            self.total_bytes += len(data)
            self.level.update(data)
            frame = AudioFrame(data=data, timestamp=ts,
                               frame_count=len(data) // (2 * self.channels))
            try:
                self._queue.put_nowait(frame)
            except Full:
                try:
                    self._queue.get_nowait()
                except Empty:
                    pass
                self.dropped_frames += 1
                try:
                    self._queue.put_nowait(frame)
                except Full:
                    self.dropped_frames += 1
        except Exception as e:  # pragma: no cover — audio thread protection
            self._callback_error = e
            logger.exception('MacRecorder callback error: %s', e)

    def _on_error(self, exc: Exception) -> None:
        self._callback_error = exc
        logger.error('System audio capture failed: %s', exc)

    def drain(self, timeout: float = 0.0) -> list[AudioFrame]:
        out: list[AudioFrame] = []
        try:
            out.append(self._queue.get(timeout=timeout) if timeout > 0 else self._queue.get_nowait())
        except Empty:
            return out
        while True:
            try:
                out.append(self._queue.get_nowait())
            except Empty:
                break
        return out

    def get_callback_error(self) -> Optional[Exception]:
        return self._callback_error

    def drain_events(self) -> list[dict]:
        return []

    def __enter__(self) -> 'MacRecorder':
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


# ---------------------------------------------------------------- sessions (app_audio)

_name_cache: dict[int, str] = {}


def _app_name(pid: int) -> Optional[str]:
    """psutil process name of the app (responsible pid): 'zoom.us', 'msteams', 'google chrome'."""
    if pid in _name_cache:
        return _name_cache[pid] or None
    try:
        proc = psutil.Process(pid)
        exe_path = proc.exe()
        # Only real apps (bundles) — system daemons (audiomxd, assistantd, …) are not callers.
        # Chrome runs from a code-sign clone: «…/code_sign_clone/…/Google Chrome.app.bundle/Contents/MacOS/».
        is_app = '.app/Contents/MacOS/' in exe_path or '.app.bundle/Contents/MacOS/' in exe_path
        name = proc.name() if is_app else ''
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None
    _name_cache[pid] = name
    if len(_name_cache) > 2048:
        _name_cache.clear()
    return name or None


def list_processes() -> list[dict]:
    if not helper_available():
        raise RuntimeError('recall-audio helper is not built (macos/build.sh)')
    res = subprocess.run([helper_path(), 'processes'], capture_output=True, text=True, timeout=5)
    if res.returncode != 0:
        raise RuntimeError(f'recall-audio processes rc={res.returncode}: {res.stderr.strip()[:300]}')
    return json.loads(res.stdout or '[]')


def enumerate_sessions() -> list[tuple[int, str, str, Optional[str]]]:
    """``(pid, state, endpoint, exe)`` for every app with an audio OUTPUT client (C3 rows).

    The pid is the responsible app (Chrome, not «Google Chrome Helper»), so ``session_roots``
    and the include/exclude tap address the whole app."""
    rows = []
    for p in list_processes():
        rpid = int(p.get('responsible_pid') or p.get('pid') or 0)
        name = _app_name(rpid)
        if not name:
            continue
        state = 'active' if p.get('running_output') else 'inactive'
        rows.append((rpid, state, 'System output', name))
    return rows


def enumerate_call_sessions() -> list[tuple[str, int, str, str, Optional[str], float]]:
    """``(flow, pid, state, endpoint, exe, peak)`` rows for the call watcher (K2).

    Core Audio exposes «is running input/output» per process, not a meter: a running side
    reports peak 1.0, so the watcher's «voiced» test reduces to «the app holds mic AND output»."""
    rows = []
    for p in list_processes():
        rpid = int(p.get('responsible_pid') or p.get('pid') or 0)
        name = _app_name(rpid)
        if not name:
            continue
        for flow, key in (('mic', 'running_input'), ('out', 'running_output')):
            running = bool(p.get(key))
            rows.append((flow, rpid, 'active' if running else 'inactive', 'default',
                         name, 1.0 if running else 0.0))
    return rows
