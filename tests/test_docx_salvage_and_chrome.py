"""A cut-off .docx (mail attachment without its zip directory) still yields its text;
Chrome's code-sign clone («Google Chrome.app.bundle») counts as an app for the call watcher."""
from __future__ import annotations

import docx
import pytest

from app.services import document_parser


def _truncated_docx(tmp_path):
    d = docx.Document()
    d.add_heading("CFO-синхронізація", level=1)
    d.add_paragraph("Рішення: бухгалтерка лишається & «misto».")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Р-1", "Погоджено"
    t.cell(1, 0).text, t.cell(1, 1).text = "Р-2", "Відкрито"
    full = tmp_path / "full.docx"
    d.save(full)
    data = full.read_bytes()
    cut = tmp_path / "cut.docx"
    cut.write_bytes(data[:data.rfind(b"PK\x05\x06") - 200])   # drop the zip directory
    return cut


def test_truncated_docx_text_recovered(tmp_path):
    r = document_parser.parse_document(str(_truncated_docx(tmp_path)), filename="cut.docx")
    assert "CFO-синхронізація" in r["text"]
    assert "бухгалтерка лишається & «misto»" in r["text"]
    assert "| Р-1 | Погоджено |" in r["text"]


def test_garbage_docx_still_fails(tmp_path):
    p = tmp_path / "bad.docx"
    p.write_bytes(b"not a zip at all")
    with pytest.raises(Exception):
        document_parser.parse_document(str(p), filename="bad.docx")


def test_chrome_code_sign_clone_is_an_app(monkeypatch):
    from app.services.recording import mac_audio

    class P:
        def __init__(self, pid):
            pass

        def exe(self):
            return ("/private/var/folders/x/X/com.google.Chrome.code_sign_clone/code_sign_clone.abc/"
                    "Google Chrome.app.bundle/Contents/MacOS/Google Chrome")

        def name(self):
            return "Google Chrome"

    mac_audio._name_cache.clear()
    monkeypatch.setattr(mac_audio.psutil, "Process", P)
    assert mac_audio._app_name(424242) == "Google Chrome"
    mac_audio._name_cache.clear()
