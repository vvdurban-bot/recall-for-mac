#!/bin/bash
# Recall — Hugging Face token for speaker diarization (pyannote), macOS.
# Asks for the token in a hidden Mac dialog, checks it can open both gated pyannote models,
# writes HF_TOKEN to .env and restarts Recall. The token never appears on screen or in a log.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python

TOKEN=$(osascript -e 'text returned of (display dialog "Paste your Hugging Face token (starts with hf_):" default answer "" with hidden answer with title "Recall — speaker recognition" buttons {"Cancel", "OK"} default button "OK")' 2>/dev/null) || exit 1
TOKEN=$(echo "$TOKEN" | grep -oE 'hf_[A-Za-z0-9]{20,}' | head -1)

echo "== Checking the token =="
HF_CHECK_TOKEN="$TOKEN" "$PY" - <<'EOF'
import os, sys
from huggingface_hub import HfApi
tok = os.environ["HF_CHECK_TOKEN"]
api = HfApi(token=tok)
if not tok.startswith("hf_"):
    print("Pasted text does not look like a token (must start with hf_), length", len(tok)); sys.exit(2)
# No whoami(): it is rate-limited and fails on a quick re-run. The gated downloads prove the
# token works AND the licences are accepted.
from huggingface_hub.utils import GatedRepoError, HfHubHTTPError
bad = []
for repo in ("pyannote/speaker-diarization-3.1", "pyannote/segmentation-3.0"):
    try:
        api.hf_hub_download(repo, "config.yaml", force_download=True)
        print("  access OK:", repo)
    except GatedRepoError:
        print("  NO ACCESS (licence not accepted):", repo); bad.append(repo)
    except HfHubHTTPError as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        print("  HTTP", code, repo)
        sys.exit(2 if code == 401 else 4)
sys.exit(3 if bad else 0)
EOF
rc=$?
if [ $rc -eq 2 ]; then
  osascript -e 'display alert "Recall" message "The token is not valid. Copy it again and re-run this file."'; exit 1
elif [ $rc -eq 3 ]; then
  osascript -e 'display alert "Recall" message "The token works, but the model licence is not accepted yet. Open both pyannote pages, press Agree, then re-run this file."'; exit 1
elif [ $rc -eq 4 ]; then
  osascript -e 'display alert "Recall" message "Hugging Face did not answer (network or rate limit). Wait a minute and re-run this file."'; exit 1
elif [ $rc -ne 0 ]; then
  echo "Check failed (rc=$rc)"; read -r -p "Press Enter to close"; exit 1
fi

HF_CHECK_TOKEN="$TOKEN" "$PY" -c "
import os
from app.core import env_file
env_file.set_env_var('HF_TOKEN', os.environ['HF_CHECK_TOKEN'])
" || exit 1
echo "Token saved to .env"

echo "Restarting Recall…"
osascript -e 'quit app "Recall"' 2>/dev/null
sleep 5
open -a /Applications/Recall.app
osascript -e 'display notification "Speaker recognition is connected" with title "Recall"'
echo "Done. You can close this window."
