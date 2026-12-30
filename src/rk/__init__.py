"""research-claims-kit v3 (`rk`): provenance-first research claims, gates, and binding."""
from __future__ import annotations

from .provenance import BlindLockError, RunContext, run_context, seal_json

__version__ = "3.0.0"

# Convenient Python library entrypoint: `with rk.run("exp01", ...): ...`
run = run_context

__all__ = [
    "__version__",
    "BlindLockError",
    "RunContext",
    "run",
    "run_context",
    "seal_json",
]
