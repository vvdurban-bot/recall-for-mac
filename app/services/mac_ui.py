"""macOS native UI primitives through ``osascript`` (no pip dependency).

The Mac counterparts of the Windows toast (``recording/toast.py``) and MessageBox
(``approvals.py``):

- :func:`notify` — a Notification Center banner (no buttons);
- :class:`MacNotifier` — the call-prompt notifier (``show``/``remove``): a dialog with up to three
  buttons; a pressed button opens its URL, exactly like the protocol-activated toast buttons;
- :func:`ask_yes_no` — a blocking Yes/No dialog that defaults to «No» and gives up on timeout.

Every function returns a value and never raises: a missing dialog must not break its caller.
"""
from __future__ import annotations

import logging
import subprocess
import threading
from typing import Optional

logger = logging.getLogger(__name__)


def _q(s: str) -> str:
    """AppleScript string literal."""
    return '"' + str(s).replace('\\', '\\\\').replace('"', '\\"') + '"'


def notify(title: str, body: str, subtitle: str = '') -> bool:
    script = f'display notification {_q(body)} with title {_q(title)}'
    if subtitle:
        script += f' subtitle {_q(subtitle)}'
    try:
        res = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning('osascript notification failed: %s', exc)
        return False
    if res.returncode != 0:
        logger.warning('osascript notification rc=%s: %s', res.returncode, res.stderr.strip()[:300])
        return False
    return True


def _dialog_script(title: str, body: str, buttons: list[str], default: str | None,
                   cancel: str | None, timeout_s: int, icon: str = 'note') -> str:
    btns = '{' + ', '.join(_q(b) for b in buttons) + '}'
    s = f'display dialog {_q(body)} with title {_q(title)} buttons {btns}'
    if default:
        s += f' default button {_q(default)}'
    if cancel:
        s += f' cancel button {_q(cancel)}'
    s += f' with icon {icon} giving up after {int(timeout_s)}'
    # Plain StandardAdditions dialog: needs no Automation permission (System Events would).
    return ('activate\n'
            f'{s}\n'
            'set r to result\n'
            'if gave up of r then return "__timeout__"\n'
            'return button returned of r')


def _run_dialog(script: str, timeout_s: float) -> tuple[Optional[subprocess.Popen], Optional[str]]:
    try:
        p = subprocess.Popen(['osascript', '-e', script], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    except OSError as exc:
        logger.warning('osascript dialog failed to start: %s', exc)
        return None, None
    try:
        out, err = p.communicate(timeout=timeout_s + 5)
    except subprocess.TimeoutExpired:
        p.kill()
        return p, None
    if p.returncode != 0:
        # rc 1 with «User canceled» = the cancel button; anything else is a failure.
        if 'User canceled' in (err or '') or '-128' in (err or ''):
            return p, '__cancel__'
        logger.warning('osascript dialog rc=%s: %s', p.returncode, (err or '').strip()[:300])
        return p, None
    return p, (out or '').strip()


class MacNotifier:
    """``call_watch`` notifier for macOS: ``show(tag, title, body, actions)`` / ``remove(tag)``."""

    TIMEOUT_S = 120

    def __init__(self, icon_path: str | None = None):
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def show(self, tag: str, title: str, body: str, actions: list[tuple[str, str]], *,
             launch_url: str | None = None, reminder: bool = False) -> bool:
        if not actions:
            return notify(title, body)
        actions = actions[:2]
        labels = [a[0] for a in actions]
        dismiss = 'OK' if 'OK' not in labels else 'Close'
        buttons = [dismiss] + labels
        script = _dialog_script(title, body, buttons, default=labels[0], cancel=dismiss,
                                timeout_s=self.TIMEOUT_S)
        self.remove(tag)

        def _run():
            try:
                p = subprocess.Popen(['osascript', '-e', script], stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
            except OSError as exc:
                logger.warning('call prompt dialog failed: %s', exc)
                return
            with self._lock:
                self._procs[tag] = p
            out, _err = p.communicate()
            with self._lock:
                if self._procs.get(tag) is p:
                    self._procs.pop(tag, None)
            choice = (out or '').strip()
            for label, url in actions:
                if choice == label:
                    subprocess.run(['open', url], check=False)
                    return

        threading.Thread(target=_run, name=f'mac-prompt-{tag}', daemon=True).start()
        return True

    def remove(self, tag: str) -> bool:
        with self._lock:
            p = self._procs.pop(tag, None)
        if p is not None and p.poll() is None:
            p.terminate()
        return True


IDYES, IDNO = 6, 7


def ask_yes_no(title: str, text: str, timeout_s: float = 45.0) -> Optional[int]:
    """IDYES / IDNO, or None when no dialog could be shown. Default and timeout are «No»."""
    script = _dialog_script(title, text, ['No', 'Yes'], default='No', cancel='No',
                            timeout_s=max(1, int(timeout_s)), icon='caution')
    _p, choice = _run_dialog(script, timeout_s)
    if choice is None:
        return None
    return IDYES if choice == 'Yes' else IDNO
