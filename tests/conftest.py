import os
from pathlib import Path

os.environ["TIKTOKEN_CACHE_DIR"] = str(Path(__file__).parent / "fixtures" / "tiktoken_cache")
