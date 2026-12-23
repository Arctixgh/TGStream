from functools import lru_cache
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
ASSETS_DIR = WEB_DIR.parent / "assets"
WEB_IMAGE_ASSETS = frozenset(
    (
        "helper_bot.jpg",
        "main_bot.jpg",
        "tgstream-icon.png",
        "tgstream-wordmark.png",
        "worker_bot.jpg",
    )
)


@lru_cache(maxsize=8)
def load_template(name: str) -> str:
    """Read and cache an HTML template file from tgstream/web/."""
    path = WEB_DIR / name
    return path.read_text(encoding="utf-8")


def get_asset_version() -> str:
    """Return a cache-busting tag derived from asset modification times."""
    mtimes = []
    for fname in (
        "theme.css",
        "studio.css",
        "common.js",
        "tgstream-icon.png",
        "tgstream-wordmark.png",
        "main_bot.jpg",
        "helper_bot.jpg",
        "worker_bot.jpg",
    ):
        root = ASSETS_DIR if fname in WEB_IMAGE_ASSETS else WEB_DIR
        p = root / fname
        if p.is_file():
            mtimes.append(int(p.stat().st_mtime))
    return str(max(mtimes) if mtimes else 1)
