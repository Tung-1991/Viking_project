"""Display branding only; package names, runtime paths and IDs stay compatible."""

from pathlib import Path
import re

from . import __version__

APP_NAME = "VIKING"
APP_VERSION = __version__
FOOTER_NAME = "VIKING"


def git_revision(root: Path | None = None) -> str | None:
    """Read this checkout's HEAD without starting Git or accessing the network."""
    root = root or Path(__file__).resolve().parents[1]
    try:
        directory = root / ".git"
        if directory.is_file():
            link = directory.read_text(encoding="utf-8").strip()
            if not link.startswith("gitdir: "):
                return None
            directory = (root / link[8:]).resolve()
        common = directory
        if (directory / "commondir").is_file():
            common = (directory / (directory / "commondir").read_text(encoding="utf-8").strip()).resolve()
        value = (directory / "HEAD").read_text(encoding="utf-8").strip()
        for _ in range(8):
            if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
                return value.lower()
            if not value.startswith("ref: refs/"):
                return None
            reference = value[5:]
            if any(part in {"", ".", ".."} for part in reference.split("/")) or any(c in reference for c in "\\:"):
                return None
            loose = next((base / reference for base in (directory, common) if (base / reference).is_file()), None)
            if loose is not None:
                value = loose.read_text(encoding="utf-8").strip()
                continue
            packed = common / "packed-refs"
            if not packed.is_file():
                return None
            value = next((parts[0] for line in packed.read_text(encoding="utf-8").splitlines()
                          if len(parts := line.split()) == 2 and parts[1] == reference), "")
        return None
    except (OSError, UnicodeError, ValueError):
        return None


def footer_text(revision: str | None) -> str:
    return f"{FOOTER_NAME} V{APP_VERSION} - {revision[:7] if revision else 'LOCAL'}"


def window_title(section: str) -> str:
    return f"{APP_NAME} · {section}"
