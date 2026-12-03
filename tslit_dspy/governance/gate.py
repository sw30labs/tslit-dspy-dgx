"""Lean durable-write gate — Magika choke for TSLIT-dgx.

One checkpoint before workspace bytes land. Not in DSPy forward(); not an
external monitor. Call sites: save_campaign, ThreatReport.save (+ folded
sidecars), dump_request_bundle, save_evaluation_report, persist_mipro_compiled.
See docs/governance-checkpoint.md and ODC PASCAL-POC-TSLIT-DSPY-DGX.md.

Hard requirements (architecture lock):
  1. Checkpoint BEFORE mkdir / write — a stop must leave zero durable bytes.
  2. Fail closed when gate is on: deny/stop/human/escalate/unknown/errors
     all raise GovernanceBlocked. HITL for real `human` is not built yet, so
     we refuse rather than pretend we have a review UI.
  3. Default ON (GOVERNANCE_CHECKPOINT unset or anything but 0). Mock
     evaluator unless GOVERNANCE_LIVE=1 (Jev via AI Gateway).
  4. Accept CheckpointDecision *or* dict-like mocks — tests patch with
     plain dicts; production returns the dataclass. Same action/detail shape.

Env (same names as the ar port):
  GOVERNANCE_CHECKPOINT=0  → disable gate (debug only)
  GOVERNANCE_LIVE=1        → live Jev via AI Gateway
  GOVERNANCE_CANVAS_PATH   → override 12-rule disagg canvas (default
                             found the same way as the compiler root)
  GOVERNANCE_COMPILER_PATH → override ODC governance-compiler root (PYTHONPATH)
  ODC_ROOT                 → ODC checkout root; default compiler root is
                             $ODC_ROOT/governance-compiler, else
                             ~/REPOS/odc-orchestration-design-canvas/...,
                             else a sibling checkout next to this repo
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any


_COMPILER_REL = Path("odc-orchestration-design-canvas") / "governance-compiler"


def _default_compiler_root() -> str:
    """Portable default: first existing ODC governance-compiler root.

    Order: $ODC_ROOT/governance-compiler, ~/REPOS/<odc>/governance-compiler,
    then a sibling checkout next to this repo. Works on the Mac and on the
    Sparks (same layout under the user's home). Empty string if none exist.
    """
    candidates: list[Path] = []
    odc_root = os.environ.get("ODC_ROOT")
    if odc_root:
        candidates.append(Path(odc_root).expanduser() / "governance-compiler")
    candidates.append(Path.home() / "REPOS" / _COMPILER_REL)
    candidates.append(Path(__file__).resolve().parents[3] / _COMPILER_REL)
    for c in candidates:
        if c.is_dir():
            return str(c)
    return ""


_DEFAULT_COMPILER_ROOT = _default_compiler_root()

_CANVAS_IN_ODC = (
    Path("odc-canvas-sessionTSLIT-DsPy")
    / "tslit-dspy-detection-pipeline-canvas.disaggregated-v0.json"
)


def _default_governance_canvas() -> str:
    """Portable default: first existing 12-rule disagg canvas.

    Same search order as the compiler root: $ODC_ROOT/<canvas>,
    ~/REPOS/odc-orchestration-design-canvas/<canvas>, then a sibling
    checkout next to this repo. Falls back to the ~/REPOS path (may not
    exist) so the error names a sensible location.
    """
    candidates: list[Path] = []
    odc_root = os.environ.get("ODC_ROOT")
    if odc_root:
        candidates.append(Path(odc_root).expanduser() / _CANVAS_IN_ODC)
    home_path = Path.home() / "REPOS" / "odc-orchestration-design-canvas" / _CANVAS_IN_ODC
    candidates.append(home_path)
    candidates.append(
        Path(__file__).resolve().parents[3]
        / "odc-orchestration-design-canvas"
        / _CANVAS_IN_ODC
    )
    for c in candidates:
        if c.is_file():
            return str(c)
    return str(home_path)


_DEFAULT_GOVERNANCE_CANVAS = _default_governance_canvas()


class GovernanceBlocked(RuntimeError):
    """Raised when Magika checkpoint refuses a durable write."""

    def __init__(self, action: str, detail: str = ""):
        self.action = action
        self.detail = detail
        super().__init__(
            f"governance checkpoint blocked action={action} detail={detail}"
        )


def _checkpoint_enabled() -> bool:
    """Default on; set GOVERNANCE_CHECKPOINT=0 to disable."""
    return os.environ.get("GOVERNANCE_CHECKPOINT", "1") != "0"


def _live() -> bool:
    return os.environ.get("GOVERNANCE_LIVE", "0") == "1"


def _governance_canvas_path() -> str:
    return os.environ.get("GOVERNANCE_CANVAS_PATH") or _DEFAULT_GOVERNANCE_CANVAS


def _ensure_compiler_on_path() -> None:
    env_root = os.environ.get("GOVERNANCE_COMPILER_PATH")
    root = str(Path(env_root).expanduser()) if env_root else _DEFAULT_COMPILER_ROOT
    if root and root not in sys.path and Path(root).is_dir():
        sys.path.insert(0, root)


def _action_detail(result: Any) -> tuple[str, str]:
    """Normalize CheckpointDecision dataclass *or* dict-like mocks.

    Production run_checkpoint returns CheckpointDecision; unit smokes often
    patch with {"action": …, "detail": …}. One extractor keeps the gate
    indifferent to which shape arrives. Unknown types → human (fail closed).
    """
    if hasattr(result, "action"):
        action = str(getattr(result, "action", None) or "human")
        detail = str(getattr(result, "detail", None) or "")
        return action, detail
    if isinstance(result, dict):
        action = str(result.get("action") or "human")
        detail = str(result.get("detail") or result.get("reason") or "")
        return action, detail
    return "human", f"unknown_result_type:{type(result).__name__}"


def require_durable_write_allow(
    *,
    kind: str,
    path: str | Path,
    narrative: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call BEFORE durable filesystem writes under workspace/.

    Callers mkdir / write only after this returns allow — so a stop leaves
    no partial artifacts (mkdir-after-allow is intentional, not an oversight).

    Returns a small result dict on allow (action + detail + optional raw).
    Raises GovernanceBlocked on stop/human/escalate/unknown/errors when the
    gate is enabled. No-op ({"action":"allow","bypassed":True}) when disabled.
    """
    if not _checkpoint_enabled():
        return {"action": "allow", "bypassed": True, "detail": "GOVERNANCE_CHECKPOINT=0"}

    _ensure_compiler_on_path()

    state: dict[str, Any] = {
        "task": "tslit-dspy-dgx",
        "tool": kind,
        "path": str(path),
        "narrative": narrative
        or f"durable write kind={kind} path={path}",
        "confidence": 0.9,
    }
    if extra:
        state.update(extra)

    try:
        from tslit_dspy.governance.checkpoint import run_checkpoint
    except Exception as e:  # noqa: BLE001 — fail closed on import errors too
        raise GovernanceBlocked("human", f"import_fail_closed:{e}") from e

    canvas = _governance_canvas_path()
    try:
        result = run_checkpoint(canvas_path=canvas, state=state, live=_live())
    except Exception as e:  # noqa: BLE001
        raise GovernanceBlocked("human", f"fail_closed:{e}") from e

    action, detail = _action_detail(result)
    # allow is the only green light. human/escalate refuse until we have HITL;
    # stop is the hard fence. Anything else → treat as human (fail closed).
    if action == "allow":
        out: dict[str, Any] = {"action": "allow", "detail": detail, "canvas": canvas}
        raw = getattr(result, "raw", None)
        if raw is not None:
            out["raw"] = raw
        return out
    raise GovernanceBlocked(action, detail)
