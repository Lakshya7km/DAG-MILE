"""
In-memory session manager for storing DataFrames, uploaded metadata,
human-readable logs, and structured JSON audit provenance.
"""
from datetime import datetime, timezone
import uuid
from typing import Any, Dict, Optional

_SESSIONS: Dict[str, Any] = {}


def new_session() -> str:
    sid = str(uuid.uuid4())
    _SESSIONS[sid] = {
        "files": {},         # filename -> pd.DataFrame
        "log": {},           # filename -> list of log strings
        "audit_events": [],  # list of structured provenance dicts
        "conflicts": [],     # relationship dicts
    }
    return sid


def get_session(session_id: str) -> dict:
    if session_id not in _SESSIONS:
        raise KeyError("Session not found")
    return _SESSIONS[session_id]


def add_file(session_id: str, filename: str, df):
    s = get_session(session_id)
    s["files"][filename] = df
    if filename not in s["log"]:
        s["log"][filename] = []


def get_df(session_id: str, filename: str):
    s = get_session(session_id)
    if filename not in s["files"]:
        raise KeyError(f"File '{filename}' not found in session")
    return s["files"][filename]


def set_df(session_id: str, filename: str, df):
    s = get_session(session_id)
    s["files"][filename] = df


def log(session_id: str, filename: str, message: str):
    s = get_session(session_id)
    if filename not in s["log"]:
        s["log"][filename] = []
    s["log"][filename].append(message)


def record_audit(
    session_id: str,
    action: str,
    source_file: str,
    original_col: Optional[str] = None,
    canonical_col: Optional[str] = None,
    unit: Optional[str] = None,
    cells_affected: int = 0,
    config: Optional[Dict[str, Any]] = None,
    human_approved: bool = True,
):
    """Appends a structured provenance record to the session audit trail."""
    s = get_session(session_id)
    s.setdefault("audit_events", []).append({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "source_file": source_file,
        "original_col": original_col,
        "canonical_col": canonical_col,
        "unit": unit,
        "cells_affected": int(cells_affected),
        "config": config or {},
        "human_approved": bool(human_approved),
    })
