# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Portable resolution of external Course of Temptation assets.

kp2ml never hard-codes a machine-specific path.  Each external asset is
resolved in this order:

1. its dedicated environment variable (e.g. ``KP2ML_COT_HTML``);
2. ``KP2ML_GAME_DIR`` when set;
3. the well-known CoT layout relative to the project root and each of its
   ancestors, then the current working directory and each of its ancestors;
4. a placeholder path under the project root (reported usefully when the
   asset is missing).

External assets are not bundled with this repository.  A clone placed inside
a CoT workspace (for example ``<CoT>/tools/kp2ml``) is discovered
automatically; any other layout can be configured through the variables
above or the matching CLI options.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

COT_HTML_BASENAME = "CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html"
ECOSYSTEM_LINUX_ZIP_REL = Path("KittyEcosystem") / "KittyEcosystem_Linux.v1.zip"
COT_PACK_REL = Path(".agents") / "skills" / "cot-mod-dev" / "scripts" / "cot_pack.py"
COT_SMOKE_REL = (
    Path(".agents") / "skills" / "cot-mod-testing" / "scripts" / "cot_smoke_check.mjs"
)
KITTY_MODS_REL = Path("kitty-mods")

ENV_GAME_DIR = "KP2ML_GAME_DIR"
ENV_COT_HTML = "KP2ML_COT_HTML"
ENV_ECOSYSTEM_ZIP = "KP2ML_ECOSYSTEM_ZIP"
ENV_COT_PACK = "KP2ML_COT_PACK"
ENV_COT_SMOKE = "KP2ML_COT_SMOKE"
ENV_KITTY_MODS_DIR = "KP2ML_KITTY_MODS_DIR"


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else None


def _ancestors(start: Path) -> list[Path]:
    try:
        current = start.resolve()
    except OSError:
        current = start.absolute()
    out: list[Path] = []
    while True:
        out.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    return out


def search_roots() -> list[Path]:
    """Directories where the CoT asset layout may live, nearest first."""
    roots: list[Path] = []

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path.absolute()
        if resolved not in roots:
            roots.append(resolved)

    game_dir = _env_path(ENV_GAME_DIR)
    if game_dir is not None:
        add(game_dir)
    for start in (PROJECT_ROOT, Path.cwd()):
        for ancestor in _ancestors(start):
            add(ancestor)
    return roots


def _resolve(
    env_var: str,
    rel_paths: tuple[Path, ...],
    *,
    expect_dir: bool = False,
) -> Path:
    override = _env_path(env_var)
    if override is not None:
        return override
    for root in search_roots():
        for rel in rel_paths:
            candidate = root / rel
            if (candidate.is_dir() if expect_dir else candidate.is_file()):
                return candidate
    return PROJECT_ROOT / rel_paths[0]


def resolve_cot_html() -> Path:
    """Base CoT ModLoader HTML (``KP2ML_COT_HTML``)."""
    return _resolve(ENV_COT_HTML, (Path(COT_HTML_BASENAME),))


def resolve_ecosystem_zip() -> Path:
    """Route D KittyEcosystem zip (``KP2ML_ECOSYSTEM_ZIP``)."""
    return _resolve(
        ENV_ECOSYSTEM_ZIP,
        (ECOSYSTEM_LINUX_ZIP_REL, Path("KittyEcosystem_Linux.v1.zip")),
    )


def resolve_cot_pack_script() -> Path:
    """External cot_pack.py validator (``KP2ML_COT_PACK``)."""
    return _resolve(ENV_COT_PACK, (COT_PACK_REL, Path("cot_pack.py")))


def resolve_cot_smoke_script() -> Path:
    """External cot_smoke_check.mjs helper (``KP2ML_COT_SMOKE``)."""
    return _resolve(ENV_COT_SMOKE, (COT_SMOKE_REL, Path("cot_smoke_check.mjs")))


def resolve_kitty_mods_dir() -> Path:
    """Real kitty-mods fixture directory (``KP2ML_KITTY_MODS_DIR``)."""
    return _resolve(ENV_KITTY_MODS_DIR, (KITTY_MODS_REL,), expect_dir=True)
