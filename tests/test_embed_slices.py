"""_encode takes the lock per slice, so a search query is not stuck behind a whole document;
after a GPU out-of-memory the model goes back to the GPU after GPU_RETRY_AFTER_S."""
import numpy as np

from app.services import embeddings as emb


class FakeModel:
    def __init__(self):
        self.calls, self.device, self.moves = [], "mps", []

    def encode(self, texts, **kw):
        assert not emb._encode_lock.acquire(blocking=False)   # held during each slice
        self.calls.append(len(texts))
        return np.ones((len(texts), 3), dtype=np.float32)

    def to(self, dev):
        self.moves.append(dev)
        self.device = dev


def test_slices_and_gpu_retry(monkeypatch):
    m = FakeModel()
    monkeypatch.setattr(emb, "_get_model", lambda: m)
    out = emb._encode([f"t{i}" for i in range(70)], batch_size=32)
    assert out.shape == (70, 3) and m.calls == [32, 32, 6]
    monkeypatch.setattr(emb, "_cpu_since", 0.0)          # long ago on CPU
    emb._encode(["q"], batch_size=32)
    assert m.moves == ["mps"] and emb._cpu_since is None
