from functools import lru_cache
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=8)
def load_template(name: str) -> str:
    """Read and cache an HTML template file from tgstream/web/."""
    path = WEB_DIR / name
    return path.read_text(encoding="utf-8")
