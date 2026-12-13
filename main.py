import io
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import List, Optional
import numpy as np
import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

# ── Project modules ─────────────────────────────────────────────────
import config  # noqa: F401  — loads .env, must be imported FIRST
import session as sess
import supabase_storage as storage
import llm_service
import units
from preprocessing import apply_preprocessing, suggest_actions
from schema import detect_relationships, parse_number_word, profile_dataframe
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-5s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("dag_mile")

app = FastAPI(title="DAG-MILE API", version="0.2.0")


def _request_summary(body: bytes, content_type: str) -> str:
    if "multipart/form-data" in content_type:
        return "multipart/form-data (payload omitted)"
    if "application/json" not in content_type or not body:
        return "none"
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return f"invalid JSON ({len(body)} bytes)"
    if not isinstance(payload, dict):
        return f"JSON {type(payload).__name__}"

    summary = {"keys": sorted(payload)}
    for key, allowed in (("operation", {"join", "concat"}), ("how", {"inner", "left", "right", "outer"})):
        value = payload.get(key)
        if isinstance(value, str) and value in allowed:
            summary[key] = value
    if isinstance(payload.get("drop_duplicates"), bool):
        summary["drop_duplicates"] = payload["drop_duplicates"]
    for key in ("columns", "renames", "files"):
        value = payload.get(key)
        if isinstance(value, (dict, list)):
            summary[f"{key}_count"] = len(value)
    return json.dumps(summary, ensure_ascii=False, sort_keys=True)


def _response_summary(body: bytes) -> str:
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return f"JSON parse failed ({len(body)} bytes)"
    if not isinstance(payload, dict):
        return f"JSON {type(payload).__name__}"

    summary = {"keys": sorted(payload)}
    for key in ("status", "rows", "cols", "n_rows", "n_cols", "duplicate_rows", "missing_cells_pct"):
        value = payload.get(key)
        if isinstance(value, (str, int, float, bool)):
            summary[key] = value
    shape = payload.get("shape")
    if isinstance(shape, list) and all(isinstance(v, int) for v in shape):
        summary["shape"] = shape
    for key in ("files", "errors", "matches", "columns", "log"):
        value = payload.get(key)
        if isinstance(value, (dict, list)):
            summary[f"{key}_count"] = len(value)
    detail = payload.get("detail")
    if detail is not None:
        summary["detail_type"] = type(detail).__name__
    return json.dumps(summary, ensure_ascii=False, sort_keys=True)


@app.middleware("http")
async def log_requests_and_responses(request: Request, call_next):
    start = time.perf_counter()
    request_id = uuid.uuid4().hex[:8]
    method, path = request.method, request.url.path
    content_type = request.headers.get("content-type", "none")
    content_length = request.headers.get("content-length", "unknown")
    body = await request.body() if "application/json" in content_type else b""
    query_keys = sorted(request.query_params.keys())
    request.state.request_id = request_id
    logger.info(
        "HTTP IN id=%s method=%s path=%s query_keys=%s content_type=%s content_length=%s request=%s",
        request_id, method, path, query_keys, content_type, content_length,
        _request_summary(body, content_type),
    )

    try:
        response = await call_next(request)
    except Exception:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        logger.exception(
            "HTTP OUT id=%s method=%s path=%s status=500 elapsed_ms=%.1f response=unhandled exception",
            request_id, method, path, elapsed_ms,
        )
        raise

    elapsed_ms = (time.perf_counter() - start) * 1000.0

    response_type = response.headers.get("content-type", "none")
    if "application/json" in response_type:
        chunks = [chunk async for chunk in response.body_iterator]
        response_body = b"".join(chunks)
        logger.info(
            "HTTP OUT id=%s method=%s path=%s status=%d elapsed_ms=%.1f content_type=%s response=%s",
            request_id, method, path, response.status_code, elapsed_ms, response_type,
            _response_summary(response_body),
        )
        return Response(
            content=response_body,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
            background=response.background,
        )

    if "text/csv" in response_type:
        response_label = "CSV download"
    elif "text/html" in response_type:
        response_label = "HTML page"
    elif "javascript" in response_type:
        response_label = "JavaScript asset"
    elif "text/css" in response_type:
        response_label = "CSS asset"
    else:
        response_label = "stream or empty response"
    if "attachment" in response.headers.get("content-disposition", "").lower():
        response_label += " (attachment)"
    logger.info(
        "HTTP OUT id=%s method=%s path=%s status=%d elapsed_ms=%.1f content_type=%s content_length=%s response=%s",
        request_id, method, path, response.status_code, elapsed_ms, response_type,
        response.headers.get("content-length", "unknown"), response_label,
    )
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Log Supabase & LLM status at startup
@app.on_event("startup")
def _log_config():
    if storage.is_configured():
        logger.info("✓ Supabase Storage is configured (bucket: %s)", storage.SUPABASE_BUCKET)
    else:
        logger.info("ℹ Supabase Storage is NOT configured — files will be kept in-memory only")

    if llm_service.is_configured():
        logger.info("✓ LLM Semantic Matching is configured (model: %s)", config.LLM_MODEL)
    else:
        logger.info("ℹ LLM Semantic Matching is NOT configured — fallback to regex/Jaccard matching")

PROJECT_DIR = Path(__file__).resolve().parent

@app.get("/", include_in_schema=False)
def home():
    return FileResponse(PROJECT_DIR / "index.html")

@app.get("/style.css", include_in_schema=False)
def style():
    return FileResponse(PROJECT_DIR / "style.css", media_type="text/css")

@app.get("/app.js", include_in_schema=False)
def javascript():
    return FileResponse(PROJECT_DIR / "app.js", media_type="application/javascript")


def standardize_col_name(col: str, keep_units: bool = False) -> str:
    """Domain-agnostic header cleaner: normalizes whitespace, underscores, and unit parentheses."""
    col_str = re.sub(r"\s+", " ", str(col).replace("\xa0", " ")).strip()
    col_str = re.sub(r"_+", "_", col_str)

    if not keep_units and "(" in col_str and ")" in col_str:
        col_str = re.sub(r"\s*\([^)]*\)", "", col_str).strip()
    else:
        col_str = re.sub(r"\s*\(\s*", " (", col_str)
        col_str = re.sub(r"\s*\)\s*", ")", col_str)

    return col_str


def parse_excel_workbook(raw_bytes: bytes) -> pd.DataFrame:
    """
    Domain-agnostic multi-sheet Excel parser powered by llm_service._detect_layout():
    1. Automatically locates headers, multi-row headers, and unit rows for any domain
    2. Stops before summary/footer blocks (Min/Max/Avg/Total/Done by/Comments)
    3. Converts non-numeric sentinel tokens to NaN ONLY in numeric columns (preserves text/IDs)
    4. Prefers granular sheets over aggregate summary tabs when both exist
    """
    xl = pd.ExcelFile(io.BytesIO(raw_bytes))
    all_dfs = []

    numbered_sheets = [s for s in xl.sheet_names if s.strip().isdigit()]
    summary_sheets = [s for s in xl.sheet_names if any(k in s.upper() for k in ("MONTHLY", "SUMMARY"))]

    if numbered_sheets:
        sheets_to_read = numbered_sheets
    elif summary_sheets and len(xl.sheet_names) > len(summary_sheets):
        sheets_to_read = [s for s in xl.sheet_names if s not in summary_sheets]
    else:
        sheets_to_read = xl.sheet_names

    for sheet in sheets_to_read:
        raw_df = xl.parse(sheet, header=None)
        if raw_df.empty:
            continue

        lay = llm_service._detect_layout(raw_df)
        if not lay.get("ok"):
            continue

        headers = []
        for j, name in enumerate(lay["names"]):
            unit = lay["units"][j]
            if unit and f"({unit})" not in name:
                raw_h = f"{name} ({unit})"
            else:
                raw_h = name
            headers.append(standardize_col_name(raw_h, keep_units=True))

        data_df = raw_df.iloc[lay["data_start"]: lay["data_end"] + 1, lay["act"]].copy()
        data_df.columns = headers
        data_df = data_df.dropna(how="all")

        if data_df.empty:
            continue

        # Guard against any stray summary/footer labels in the first column
        first_col = data_df.columns[0]
        first_vals = data_df[first_col].astype(str).str.strip()
        is_footer_row = first_vals.apply(
            lambda x: bool(llm_service._AGG_RE.match(x) or llm_service._FOOT_RE.match(x))
        )
        data_df = data_df[~is_footer_row]
        data_df = data_df.dropna(axis=1, how="all")

        if not data_df.empty:
            all_dfs.append(data_df)

    if not all_dfs:
        return pd.DataFrame()

    final_df = pd.concat(all_dfs, ignore_index=True)

    # Full-workbook numeric & sentinel coercion: if >= 50% of non-null values across
    # all sheets are numeric, coerce the column with _to_float so any sheet-level
    # sentinel strings (e.g. 'Invalid', 'Pw.Off', 'N/A', '--') become NaN, while
    # genuine text/ID columns (0% numeric) are preserved intact.
    for col in final_df.columns:
        s = final_df[col]
        if pd.api.types.is_datetime64_any_dtype(s) or pd.api.types.is_numeric_dtype(s):
            continue
        nn = s.dropna()
        if nn.empty:
            continue
        if sum(llm_service._ctype(v) == "d" for v in nn.head(30)) / min(len(nn), 30) >= 0.8:
            continue
        converted = nn.map(llm_service._to_float)
        if converted.notna().mean() >= 0.5:
            non_num = nn[converted.isna()]
            if non_num.map(lambda v: parse_number_word(v) is not None).any():
                continue
            final_df[col] = s.map(llm_service._to_float)

    return final_df


def clean_dcr_excel(raw_bytes: bytes) -> pd.DataFrame:
    """Backwards-compatible alias for domain-agnostic parse_excel_workbook."""
    return parse_excel_workbook(raw_bytes)


def _read_any(filename: str, raw: bytes) -> pd.DataFrame:
    name = filename.lower()

    if name.endswith(".csv"):
        df = pd.read_csv(io.StringIO(llm_service._decode(raw)), sep=None, engine="python")
        df.columns = [standardize_col_name(c, keep_units=True) for c in df.columns]
        return df

    if name.endswith(".tsv"):
        df = pd.read_csv(io.StringIO(llm_service._decode(raw)), sep="\t")
        df.columns = [standardize_col_name(c, keep_units=True) for c in df.columns]
        return df

    if name.endswith(".json"):
        df = pd.read_json(io.BytesIO(raw))
        df.columns = [standardize_col_name(c, keep_units=True) for c in df.columns]
        return df

    if name.endswith((".xlsx", ".xlsm", ".xlsb", ".ods", ".xls")):
        try:
            return clean_dcr_excel(raw)
        except Exception as e:
            try:
                df = pd.read_excel(io.BytesIO(raw))
                df.columns = [standardize_col_name(c, keep_units=True) for c in df.columns]
                return df
            except Exception:
                raise ValueError(f"Could not read spreadsheet '{filename}': {str(e)}")

    raise ValueError(f"Unsupported file type: {filename}")


def _file_summary(filename: str, df: pd.DataFrame) -> dict:
    return {
        "filename": filename,
        "rows": int(df.shape[0]),
        "cols": int(df.shape[1]),
        "columns": list(df.columns.astype(str)),
    }


def _find_col(df: pd.DataFrame, target_name: str) -> str:
    """Safely finds a column name in df despite whitespace, non-breaking spaces, or casing differences."""
    if target_name in df.columns:
        return target_name
    
    clean_target = standardize_col_name(target_name, keep_units=False).lower()
    for col in df.columns:
        if standardize_col_name(col, keep_units=False).lower() == clean_target:
            return col
            
    for col in df.columns:
        if clean_target in standardize_col_name(col, keep_units=False).lower():
            return col

    raise HTTPException(
        status_code=400,
        detail=f"Column '{target_name}' not found in dataset. Available columns: {list(df.columns.astype(str))}"
    )


@app.post("/api/upload")
async def upload(files: List[UploadFile] = File(...), session_id: Optional[str] = Form(None)):
    if not session_id:
        session_id = sess.new_session()
    else:
        try:
            sess.get_session(session_id)
        except KeyError:
            session_id = sess.new_session()

    summaries = []
    errors = []
    for f in files:
        raw = await f.read()
        try:
            df = _read_any(f.filename, raw)
        except Exception as e:
            errors.append({"filename": f.filename, "error": str(e)})
            continue

        # ── Supabase backup (non-blocking, best-effort) ─────────
        supabase_info = await storage.upload_file(session_id, f.filename, raw)

        sess.add_file(session_id, f.filename, df)
        sess.log(session_id, f.filename, f"File loaded: {df.shape[0]} rows x {df.shape[1]} columns")
        sess.record_audit(
            session_id,
            action="ingest",
            source_file=f.filename,
            cells_affected=int(df.shape[0] * df.shape[1]),
            config={"supabase_backup": bool(supabase_info)},
            human_approved=True,
        )
        if supabase_info:
            sess.log(session_id, f.filename,
                     f"☁ Backed up to Supabase Storage: {supabase_info['path']}")

        summary = _file_summary(f.filename, df)
        if supabase_info:
            summary["supabase_path"] = supabase_info["path"]
            summary["supabase_url"] = supabase_info["public_url"]
        summaries.append(summary)

    return {"session_id": session_id, "files": summaries, "errors": errors}


@app.get("/api/analyze/{session_id}")
def analyze(session_id: str):
    try:
        s = sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")

    if not s["files"]:
        raise HTTPException(400, "No files uploaded in this session yet")

    profiles = {fname: profile_dataframe(df) for fname, df in s["files"].items()}
    relationships = detect_relationships(s["files"]) if len(s["files"]) > 1 else []
    s["conflicts"] = relationships

    return {
        "session_id": session_id,
        "profiles": profiles,
        "relationships": relationships,
    }


class ResolveConflictBody(BaseModel):
    file_a: str
    column_a: str
    file_b: str
    column_b: str
    decision: str
    new_name: Optional[str] = None


@app.post("/api/resolve-conflict/{session_id}")
def resolve_conflict(session_id: str, body: ResolveConflictBody):
    try:
        sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")

    if body.decision == "keep_separate":
        sess.log(session_id, body.file_a,
                  f"⚠ '{body.column_a}' kept separate from '{body.column_b}' in {body.file_b}")
        return {"status": "ok", "action": "kept_separate"}

    if body.decision in ("rename_a", "rename_b") and body.new_name:
        target_file = body.file_a if body.decision == "rename_a" else body.file_b
        target_col = body.column_a if body.decision == "rename_a" else body.column_b
        df = sess.get_df(session_id, target_file)
        real_col = _find_col(df, target_col)
        df = df.rename(columns={real_col: body.new_name})
        sess.set_df(session_id, target_file, df)
        sess.log(session_id, target_file, f"✓ Column renamed: '{real_col}' → '{body.new_name}'")
        return {"status": "ok", "action": "renamed", "file": target_file, "new_name": body.new_name}

    raise HTTPException(400, "Unrecognized decision / missing new_name")


class MergeBody(BaseModel):
    operation: str
    file_a: str
    file_b: str
    column_a: Optional[str] = None
    column_b: Optional[str] = None
    how: Optional[str] = "outer"
    new_name: str
    unit_resolutions: Optional[dict] = None


@app.post("/api/merge/{session_id}")
def merge(session_id: str, body: MergeBody):
    try:
        sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")

    df_a = sess.get_df(session_id, body.file_a).copy()
    df_b = sess.get_df(session_id, body.file_b).copy()

    # Standardize spacing/underscores while PRESERVING units so mismatches are never hidden
    df_a.columns = [standardize_col_name(c, keep_units=True) for c in df_a.columns]
    df_b.columns = [standardize_col_name(c, keep_units=True) for c in df_b.columns]

    # Detect unit conflicts across columns sharing the same base feature name
    unit_conflicts = units.detect_unit_conflicts(
        df_a, df_b, lambda b: standardize_col_name(b, keep_units=False)
    )
    resolutions = body.unit_resolutions or {}
    unresolved = [c for c in unit_conflicts if c["base_key"] not in resolutions]
    if unresolved:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Measurement unit mismatch detected. Choose a performable action for each conflict before merging.",
                "unit_conflicts": unresolved,
            },
        )

    for conflict in unit_conflicts:
        choice = resolutions.get(conflict["base_key"])
        allowed_actions = {a["action"] for a in conflict["available_actions"]}
        if choice not in allowed_actions:
            raise HTTPException(
                status_code=400,
                detail=f"Action '{choice}' is not performable for '{conflict['base_name']}' ({conflict['unit_a']} vs {conflict['unit_b']}).",
            )
        col_a, unit_a = conflict["col_a"], conflict["unit_a"]
        col_b, unit_b = conflict["col_b"], conflict["unit_b"]
        if choice == "convert_to_a":
            df_b[col_b] = units.convert_series(df_b[col_b], unit_b, unit_a)
            df_b = df_b.rename(columns={col_b: col_a})
            sess.log(session_id, body.new_name, f"✓ Unit converted in {body.file_b}: '{col_b}' → '{col_a}' ({unit_b} → {unit_a})")
            sess.record_audit(
                session_id, action="unit_conversion", source_file=body.file_b,
                original_col=col_b, canonical_col=col_a, unit=f"{unit_b}->{unit_a}",
                cells_affected=int(df_b[col_a].notna().sum()),
                config={"strategy": "convert_to_a"}, human_approved=True,
            )
        elif choice == "convert_to_b":
            df_a[col_a] = units.convert_series(df_a[col_a], unit_a, unit_b)
            df_a = df_a.rename(columns={col_a: col_b})
            sess.log(session_id, body.new_name, f"✓ Unit converted in {body.file_a}: '{col_a}' → '{col_b}' ({unit_a} → {unit_b})")
            sess.record_audit(
                session_id, action="unit_conversion", source_file=body.file_a,
                original_col=col_a, canonical_col=col_b, unit=f"{unit_a}->{unit_b}",
                cells_affected=int(df_a[col_b].notna().sum()),
                config={"strategy": "convert_to_b"}, human_approved=True,
            )
        elif choice == "keep_separate":
            sess.log(session_id, body.new_name, f"⚠ Unit conflict kept separate: '{col_a}' and '{col_b}'")
            sess.record_audit(
                session_id, action="unit_conflict_kept_separate", source_file=f"{body.file_a}+{body.file_b}",
                original_col=f"{col_a} | {col_b}", canonical_col=f"{col_a} | {col_b}",
                unit=f"{unit_a} | {unit_b}", cells_affected=0,
                config={"strategy": "keep_separate"}, human_approved=True,
            )

    if body.operation == "join":
        if not body.column_a or not body.column_b:
            raise HTTPException(400, "column_a and column_b are required for a join")
        
        col_a = _find_col(df_a, body.column_a)
        col_b = _find_col(df_b, body.column_b)

        # Harmonize join key data types if dates/timestamps (supports 24:00 & DD/MM/YYYY via _parse_dt)
        if "date" in col_a.lower() or "time" in col_a.lower() or "date" in col_b.lower() or "time" in col_b.lower():
            if not pd.api.types.is_datetime64_any_dtype(df_a[col_a]):
                df_a[col_a] = llm_service._parse_dt(df_a[col_a].tolist())[0].to_numpy()
            if not pd.api.types.is_datetime64_any_dtype(df_b[col_b]):
                df_b[col_b] = llm_service._parse_dt(df_b[col_b].tolist())[0].to_numpy()

            # Filter out NaT/null dates before merging to prevent Cartesian product of empty dates!
            df_a = df_a[df_a[col_a].notna()].copy()
            df_b = df_b[df_b[col_b].notna()].copy()

        merged = df_a.merge(
            df_b, left_on=col_a, right_on=col_b,
            how=body.how or "outer", suffixes=("_a", "_b"),
        )

        # Coalesce only columns pandas suffixed because they existed in both inputs.
        # A natural name ending in _a/_b (e.g. value_a) must remain untouched.
        cols_to_drop = []
        for base in set(df_a.columns).intersection(df_b.columns):
            col_a_pair, col_b_pair = f"{base}_a", f"{base}_b"
            if col_a_pair in merged.columns and col_b_pair in merged.columns:
                merged[base] = merged[col_a_pair].combine_first(merged[col_b_pair])
                cols_to_drop.extend([col_a_pair, col_b_pair])

        if cols_to_drop:
            merged = merged.drop(columns=cols_to_drop)

        # Drop columns that are completely empty after merge
        merged = merged.dropna(axis=1, how="all")

        # Sort by date/time if present
        if col_a in merged.columns and pd.api.types.is_datetime64_any_dtype(merged[col_a]):
            merged = merged.sort_values(by=col_a).reset_index(drop=True)

        note = f"JOIN of {body.file_a} and {body.file_b} on '{col_a}'/'{col_b}' ({body.how}) → {merged.shape[0]} rows"

    elif body.operation == "concat":
        # Preserve source file provenance per row across concatenated files
        if "source_file" not in df_a.columns:
            df_a["source_file"] = body.file_a
        if "source_file" not in df_b.columns:
            df_b["source_file"] = body.file_b

        # Drop rows where Date & Time is missing before concat
        date_col_a = [c for c in df_a.columns if "date" in c.lower() or "time" in c.lower()]
        date_col_b = [c for c in df_b.columns if "date" in c.lower() or "time" in c.lower()]
        
        if date_col_a:
            df_a = df_a[df_a[date_col_a[0]].notna()].copy()
        if date_col_b:
            df_b = df_b[df_b[date_col_b[0]].notna()].copy()

        merged = pd.concat([df_a, df_b], axis=0, ignore_index=True)
        note = f"CONCAT of {body.file_a} and {body.file_b} → {merged.shape[0]} rows (with source_file provenance)"
    else:
        raise HTTPException(400, "operation must be 'join' or 'concat'")

    # Drop rows where ALL measurement columns (non-datetime, non-provenance) are NaN
    # These are sensor-off / power-off hours in the original Excel that have a timestamp but no data
    date_cols_in_merged = [c for c in merged.columns if "date" in c.lower() or "time" in c.lower() or c == "source_file"]
    measure_cols = [c for c in merged.columns if c not in date_cols_in_merged]
    if measure_cols:
        before_drop = len(merged)
        merged = merged.dropna(subset=measure_cols, how="all").reset_index(drop=True)
        dropped = before_drop - len(merged)
        if dropped:
            sess.log(session_id, body.new_name, f"⚠ {dropped} rows with no sensor data (all-NaN measurements) removed after merge")

    sess.add_file(session_id, body.new_name, merged)
    sess.log(session_id, body.new_name, f"✓ {note}")
    sess.record_audit(
        session_id,
        action=f"merge_{body.operation}",
        source_file=f"{body.file_a} + {body.file_b}",
        canonical_col=body.new_name,
        cells_affected=int(merged.shape[0] * merged.shape[1]),
        config={
            "operation": body.operation,
            "how": body.how if body.operation == "join" else None,
            "unit_resolutions": resolutions,
        },
        human_approved=True,
    )

    return {"status": "ok", "new_file": _file_summary(body.new_name, merged)}


@app.get("/api/preprocess-suggestions/{session_id}/{filename:path}")
def preprocess_suggestions(session_id: str, filename: str):
    try:
        df = sess.get_df(session_id, filename)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return suggest_actions(df)


class PreprocessBody(BaseModel):
    drop_duplicates: bool = True
    columns: dict = {}


@app.post("/api/preprocess/{session_id}/{filename:path}")
def preprocess(session_id: str, filename: str, body: PreprocessBody):
    try:
        df = sess.get_df(session_id, filename)
    except KeyError as e:
        raise HTTPException(404, str(e))

    config_data = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    new_df, log_lines = apply_preprocessing(df, config_data)
    sess.set_df(session_id, filename, new_df)
    for line in log_lines:
        sess.log(session_id, filename, line)
    sess.record_audit(
        session_id,
        action="preprocess",
        source_file=filename,
        cells_affected=int(new_df.shape[0] * new_df.shape[1]),
        config=config_data,
        human_approved=True,
    )

    return {
        "status": "ok",
        "filename": filename,
        "shape": list(new_df.shape),
        "log": log_lines,
        "profile": profile_dataframe(new_df),
    }


@app.get("/api/download/{session_id}/{filename:path}")
def download(session_id: str, filename: str):
    try:
        df = sess.get_df(session_id, filename)
    except KeyError as e:
        raise HTTPException(404, str(e))
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    buf.seek(0)
    out_name = filename.rsplit(".", 1)[0] + "_cleaned.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{out_name}"'},
    )


@app.get("/api/download-merged/{session_id}/{filename:path}")
def download_merged(session_id: str, filename: str):
    """Download a just-joined/concatenated dataset without marking it cleaned."""
    try:
        df = sess.get_df(session_id, filename)
    except KeyError as e:
        raise HTTPException(404, str(e))
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    out_name = Path(filename).stem + ".csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{out_name}"'},
    )


@app.get("/api/preview/{session_id}/{filename:path}")
def preview_file(session_id: str, filename: str, limit: int = 100):
    """Return a small, read-only table preview for an uploaded or merged file."""
    try:
        df = sess.get_df(session_id, filename)
    except KeyError as e:
        raise HTTPException(404, str(e))
    limit = max(1, min(limit, 100))
    rows = json.loads(df.head(limit).to_json(orient="records", date_format="iso", force_ascii=False))
    return {
        "filename": filename,
        "total_rows": len(df),
        "total_columns": len(df.columns),
        "preview_rows": len(rows),
        "columns": [str(column) for column in df.columns],
        "rows": rows,
    }


@app.get("/api/download-log/{session_id}")
def download_log(session_id: str):
    try:
        s = sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")
    lines = ["DAG-MILE Transformation Log", "=" * 40, ""]
    for fname, entries in s["log"].items():
        lines.append(f"[{fname}]")
        lines.extend(f"  {e}" for e in entries)
        lines.append("")
    text = "\n".join(lines)
    return PlainTextResponse(
        text,
        headers={"Content-Disposition": 'attachment; filename="transformation_log.txt"'},
    )


@app.get("/api/download-audit/{session_id}")
def download_audit(session_id: str):
    """Downloads structured JSON audit provenance manifest for the session."""
    try:
        s = sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")
    payload = {
        "session_id": session_id,
        "audit_events": s.get("audit_events", []),
    }
    return StreamingResponse(
        iter([json.dumps(payload, indent=2)]),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="audit_provenance.json"'},
    )


@app.get("/api/session/{session_id}")
def session_state(session_id: str):
    try:
        s = sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")
    return {
        "session_id": session_id,
        "files": [_file_summary(f, df) for f, df in s["files"].items()],
        "log": s["log"],
    }


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "supabase_configured": storage.is_configured(),
        "llm_configured": llm_service.is_configured(),
        "llm_model": config.LLM_MODEL if llm_service.is_configured() else None,
        "host": config.HOST,
        "port": config.PORT,
    }


@app.post("/api/llm/harmonize-schema/{session_id}")
async def llm_harmonize(session_id: str):
    """
    Priority 2: Uses Free-tier LLM (Groq / Llama-3.3-70B) to analyze column names
    and identify synonyms/join keys across uploaded datasets.
    """
    try:
        s = sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")

    if not s["files"]:
        raise HTTPException(400, "No files uploaded in this session yet")

    result = await llm_service.harmonize_cross_file_schema(s["files"])
    return result


class LLMApplyRenamesBody(BaseModel):
    renames: List[dict]  # list of { "file": str, "old_name": str, "new_name": str }


@app.post("/api/llm/apply-renames/{session_id}")
def llm_apply_renames(session_id: str, body: LLMApplyRenamesBody):
    """
    Batch applies LLM canonical rename suggestions across datasets.
    """
    try:
        sess.get_session(session_id)
    except KeyError:
        raise HTTPException(404, "Session not found")

    applied = []
    for item in body.renames:
        fname = item.get("file")
        old_col = item.get("old_name")
        new_col = item.get("new_name")
        conf = item.get("confidence")
        approved = item.get("human_approved", True)
        if not fname or not old_col or not new_col:
            continue
        try:
            df = sess.get_df(session_id, fname)
            real_col = _find_col(df, old_col)
            _, orig_unit = units.extract_base_and_unit(real_col)
            df = df.rename(columns={real_col: new_col})
            sess.set_df(session_id, fname, df)
            sess.log(session_id, fname, f"✓ AI Standardized column (HITL approved): '{real_col}' → '{new_col}'")
            sess.record_audit(
                session_id,
                action="llm_schema_rename",
                source_file=fname,
                original_col=real_col,
                canonical_col=new_col,
                unit=orig_unit,
                cells_affected=int(len(df)),
                config={"confidence": conf},
                human_approved=bool(approved),
            )
            applied.append({"file": fname, "from": real_col, "to": new_col})
        except Exception as e:
            logger.warning("Could not apply rename %s in %s: %s", old_col, fname, e)

    return {"status": "ok", "applied": applied}


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host=config.HOST, port=config.PORT)
