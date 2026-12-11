import hashlib
from pathlib import Path

from app.ingestion.embeddings.batching import TokenCounter

_CACHE_KEY = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
_EXPECTED_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
_CACHE_FILE = Path(__file__).parents[1] / "fixtures" / "tiktoken_cache" / _CACHE_KEY


def test_bundled_tiktoken_data_matches_upstream_hash():
    assert _CACHE_FILE.is_file()
    assert hashlib.sha256(_CACHE_FILE.read_bytes()).hexdigest() == _EXPECTED_SHA256


def test_token_counter_uses_bundled_encoding_data(monkeypatch):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(_CACHE_FILE.parent))
    assert TokenCounter().count("hello world") == 2
