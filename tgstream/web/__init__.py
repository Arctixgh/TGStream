from functools import lru_cache
from pathlib import Path
import re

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

_INCLUDE_RE = re.compile(r"<!--\s*@include\s+([A-Za-z0-9_./-]+)\s*-->")


def _resolve_includes(content: str, seen: frozenset[str] = frozenset()) -> str:
    """Resolve <!-- @include relative/path.html --> directives inside WEB_DIR."""

    def _replace(match: re.Match[str]) -> str:
        rel = match.group(1).strip()
        if rel in seen or rel.startswith("/") or ".." in Path(rel).parts:
            return ""
        target = (WEB_DIR / rel).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            return ""
        if not target.is_file():
            return ""
        raw = target.read_text(encoding="utf-8")
        return _resolve_includes(raw, seen | {rel})

    return _INCLUDE_RE.sub(_replace, content)


@lru_cache(maxsize=16)
def load_template(name: str) -> str:
    """Read, compose partials, and cache an HTML template file from tgstream/web/."""
    path = WEB_DIR / name
    return _resolve_includes(path.read_text(encoding="utf-8"))


def get_asset_version() -> str:
    """Return a cache-busting tag derived from all web & image asset modification times."""
    mtimes: list[int] = []
    for ext in ("*.css", "*.js", "*.html"):
        for p in WEB_DIR.rglob(ext):
            if p.is_file():
                mtimes.append(int(p.stat().st_mtime))
    for fname in WEB_IMAGE_ASSETS:
        p = ASSETS_DIR / fname
        if p.is_file():
            mtimes.append(int(p.stat().st_mtime))
    return str(max(mtimes) if mtimes else 1)
