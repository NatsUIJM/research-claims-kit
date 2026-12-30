"""Managed git pre-commit hook (`rk hook`): auto-refreshes RESEARCH indices and blocks ONLY on real errors."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

MARK_START = "# >>> research-claims-kit v3 >>>"
MARK_END = "# <<< research-claims-kit v3 <<<"

HOOK_SNIPPET = f"""{MARK_START}
if command -v rk >/dev/null 2>&1; then
  rk index >/dev/null
  for f in RESEARCH.md RESEARCH_ALL.md; do
    if [ -f "$f" ]; then
      git add "$f"
    fi
  done
  rk check
fi
{MARK_END}
"""


def _pre_commit_path(root: Path) -> Path:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--git-path", "hooks/pre-commit"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Not a git repository: {root}")
    p = Path(proc.stdout.strip())
    return p if p.is_absolute() else (root / p)


def install_hook(root: Path) -> Path:
    hp = _pre_commit_path(root)
    hp.parent.mkdir(parents=True, exist_ok=True)
    if hp.is_file():
        txt = hp.read_text(encoding="utf-8")
        if MARK_START in txt and MARK_END in txt:
            before = txt.split(MARK_START, 1)[0]
            after = txt.split(MARK_END, 1)[1].lstrip("\n")
            new_txt = before.rstrip("\n") + "\n\n" + HOOK_SNIPPET + (("\n" + after) if after else "")
        else:
            new_txt = txt.rstrip("\n") + "\n\n" + HOOK_SNIPPET
    else:
        new_txt = "#!/usr/bin/env bash\nset -euo pipefail\n\n" + HOOK_SNIPPET

    hp.write_text(new_txt, encoding="utf-8")
    mode = hp.stat().st_mode
    hp.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hp


def remove_hook(root: Path) -> bool:
    hp = _pre_commit_path(root)
    if not hp.is_file():
        return False
    txt = hp.read_text(encoding="utf-8")
    if MARK_START not in txt or MARK_END not in txt:
        return False
    before = txt.split(MARK_START, 1)[0].rstrip("\n")
    after = txt.split(MARK_END, 1)[1].lstrip("\n")
    rem = (before + ("\n" + after if after else "")).strip()
    if rem in ("", "#!/usr/bin/env bash", "#!/usr/bin/env bash\nset -euo pipefail"):
        hp.unlink()
    else:
        hp.write_text(rem + "\n", encoding="utf-8")
    return True
