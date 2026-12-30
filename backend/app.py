from flask import Flask, request, jsonify, Response, g
from werkzeug.exceptions import HTTPException
from flask_cors import CORS
from flask_jwt_extended import JWTManager, create_access_token, jwt_required, get_jwt_identity, verify_jwt_in_request
import pandas as pd
import numpy as np
import os
import json
import traceback
from datetime import datetime
import tempfile
import time
import uuid
import functools
import logging
from contextlib import contextmanager
from util import (
    init_setup, build_tree, del_subtree, build_tree_node, split_node,
    find_var, best_split, eval_split, add_nodes, copy_node_wrapper,
    add_label, classify_dtype, create_node_datasets, find_var_regression, best_split_regression,
    track_parents, extract_dtype, MAX_BRANCHES_LIMIT, MAX_DEPTH_LIMIT, MAX_LABEL_LENGTH,
    SplitValidationError
)
from data_checks import (
    CSVValidationError, load_validated_csv, suggest_drops, fetch_public_url, CSV_READER_VERSION
)
from session import (
    SessionState, SessionStore, LocalDiskDataFrameStore, DataFrameCache,
    SessionManager, SessionDataExpired, SessionBusy, SessionCleanup, start_cleanup_scheduler,
    session_id_from_jwt
)

# Redis connection/timeout exceptions are used to map session-store
# unavailability to HTTP 503. ``redis`` is a runtime dependency; import its
# exception namespace defensively so the app still imports if it is somehow
# missing (in which case the Redis-unreachable branch simply never matches).
try:
    from redis import exceptions as redis_exceptions
    _REDIS_CONNECTION_ERRORS = (
        redis_exceptions.ConnectionError,
        redis_exceptions.TimeoutError,
    )
except Exception:  # pragma: no cover - redis is expected to be installed
    _REDIS_CONNECTION_ERRORS = ()

# S3 support
try:
    import boto3
    from botocore.exceptions import ClientError, NoCredentialsError
    S3_AVAILABLE = True
except ImportError:
    S3_AVAILABLE = False
    logging.getLogger("idt").warning("boto3 not available; S3 functionality is disabled.")

def get_s3_client():
    """Get S3 client with credentials from environment variables"""
    if not S3_AVAILABLE:
        return None
    
    try:
        return boto3.client(
            's3',
            aws_access_key_id=os.getenv('AWS_ACCESS_KEY_ID'),
            aws_secret_access_key=os.getenv('AWS_SECRET_ACCESS_KEY'),
            region_name=os.getenv('AWS_REGION', 'us-east-1')
        )
    except Exception as e:
        logger.warning(f"Warning: Could not initialize S3 client: {e}")
        return None

def is_s3_path(path):
    """Check if path is an S3 path (s3://bucket/key)"""
    return bool(path) and isinstance(path, str) and (path.startswith('s3://') or path.startswith('s3a://') or path.startswith('s3n://'))


def _s3_allowed_prefixes():
    raw = os.getenv('S3_ALLOWED_PREFIXES', '')
    return [p.strip().replace('s3a://', 's3://').replace('s3n://', 's3://') for p in raw.split(',') if p.strip()]


def check_s3_allowed(s3_path):
    """Users may only read/write S3 under S3_ALLOWED_PREFIXES (e.g. s3://bucket/idt/).

    With no prefixes configured S3 access is refused, so a logged-in user can never
    reach arbitrary buckets the server's IAM role happens to have access to.
    """
    normalized = s3_path.replace('s3a://', 's3://').replace('s3n://', 's3://')
    prefixes = _s3_allowed_prefixes()
    if not prefixes:
        raise PermissionError("S3 access is not enabled on this server (S3_ALLOWED_PREFIXES is not set).")
    if '..' in normalized.split('/') or not any(normalized.startswith(p) for p in prefixes):
        raise PermissionError(f"S3 path {s3_path} is outside the allowed location(s): {', '.join(prefixes)}")

def parse_s3_path(s3_path):
    """Parse S3 path into bucket and key"""
    if not s3_path:
        return None, None
    
    # Remove protocol
    path = s3_path.replace('s3://', '').replace('s3a://', '').replace('s3n://', '')
    
    # Split into bucket and key
    parts = path.split('/', 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    elif len(parts) == 1:
        return parts[0], ''
    else:
        return None, None

def download_from_s3(s3_path, local_path):
    """Download file from S3 to local path"""
    if not S3_AVAILABLE:
        raise ValueError("S3 support not available. Please install boto3.")
    
    check_s3_allowed(s3_path)
    bucket, key = parse_s3_path(s3_path)
    if not bucket:
        raise ValueError(f"Invalid S3 path: {s3_path}. Missing bucket name. Format: s3://bucket/key")
    if not key:
        raise ValueError(f"Invalid S3 path: {s3_path}. Missing key/path. Format: s3://bucket/key")
    
    s3_client = get_s3_client()
    if not s3_client:
        raise ValueError("Could not initialize S3 client. Check AWS credentials.")
    
    try:
        # First check if the object exists
        s3_client.head_object(Bucket=bucket, Key=key)
        # If exists, download it
        s3_client.download_file(bucket, key, local_path)
        logger.info(f"Successfully downloaded {s3_path} to {local_path}")
        return local_path
    except ClientError as e:
        error_code = e.response.get('Error', {}).get('Code', '')
        if error_code == '404' or error_code == 'NoSuchKey':
            raise ValueError(f"File not found in S3: {s3_path}. Please verify:\n"
                           f"1. The bucket name is correct: {bucket}\n"
                           f"2. The file path/key is correct: {key}\n"
                           f"3. The file exists in the S3 bucket\n"
                           f"4. You have read permissions for this S3 object")
        elif error_code == '403' or error_code == 'AccessDenied':
            raise ValueError(f"Access denied for S3 path: {s3_path}. Please check:\n"
                           f"1. AWS credentials have read permissions for bucket: {bucket}\n"
                           f"2. The file/key exists and you have access: {key}")
        else:
            raise ValueError(f"Failed to download from S3: {str(e)}\n"
                           f"Bucket: {bucket}, Key: {key}")

def upload_to_s3(local_path, s3_path):
    """Upload file from local path to S3"""
    if not S3_AVAILABLE:
        raise ValueError("S3 support not available. Please install boto3.")
    
    check_s3_allowed(s3_path)
    bucket, key = parse_s3_path(s3_path)
    if not bucket:
        raise ValueError(f"Invalid S3 path: {s3_path}. Missing bucket name.")
    if not key:
        raise ValueError(f"Invalid S3 path: {s3_path}. Missing key/path. Format: s3://bucket/key")
    
    s3_client = get_s3_client()
    if not s3_client:
        raise ValueError("Could not initialize S3 client. Check AWS credentials.")
    
    try:
        s3_client.upload_file(local_path, bucket, key)
        logger.info(f"Successfully uploaded {local_path} to {s3_path}")
        return s3_path
    except ClientError as e:
        raise ValueError(f"Failed to upload to S3: {str(e)}")

def df_to_json_safe(df):
    """Convert DataFrame to JSON-safe format by replacing NaN with None"""
    if df is None or df.empty:
        return []
    
    # Replace NaN values with None for JSON serialization
    df_clean = df.copy()
    
    # Handle different data types
    for col in df_clean.columns:
        if df_clean[col].dtype in ['float64', 'float32']:
            # Replace NaN with None for float columns
            df_clean[col] = df_clean[col].where(pd.notnull(df_clean[col]), None)
        elif df_clean[col].dtype == 'object':
            # For object columns, replace NaN with None
            df_clean[col] = df_clean[col].where(pd.notnull(df_clean[col]), None)
    
    # Convert to dict and ensure all values are JSON serializable
    result = df_clean.to_dict(orient='records')
    
    # Additional cleanup for any remaining NaN values
    for record in result:
        for key, value in record.items():
            # Skip NA check for container types; lists (e.g., list_values) are valid JSON
            if isinstance(value, (list, tuple, dict)):
                continue
            try:
                is_na = pd.isna(value) if hasattr(pd, 'isna') else (value != value)
                # If is_na is array-like, treat as not-NA to avoid ambiguous truth
                if isinstance(is_na, (np.ndarray, pd.Series)):
                    is_na = False
                if is_na:
                    record[key] = None
            except Exception:
                # On any check failure, leave the value as-is
                pass
    
    return result

app = Flask(__name__)

# Load environment variables
from dotenv import load_dotenv
load_dotenv()

logger = logging.getLogger('idt')
if not logging.getLogger().handlers:
    logging.basicConfig(level=os.getenv('LOG_LEVEL', 'INFO').upper(),
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')

# CORS: only needed when the frontend is served from another origin (e.g. the
# Vite dev server). Behind nginx both share one origin, so it stays off unless
# CORS_ORIGINS lists explicit origins ("*" is not accepted with credentials).
CORS_ORIGINS = [o.strip() for o in os.getenv('CORS_ORIGINS', '').split(',') if o.strip() and o.strip() != '*']
if CORS_ORIGINS:
    CORS(app, origins=CORS_ORIGINS, supports_credentials=True)

# Configure JWT: refuse to run with a missing or placeholder secret (anyone could
# forge tokens with a known default).
_jwt_secret = os.getenv('JWT_SECRET_KEY', '')
if len(_jwt_secret) < 16 or _jwt_secret == 'change-this-secret-key':
    raise RuntimeError("JWT_SECRET_KEY must be set to a random value of at least 16 characters "
                       "(run ./setup_user_password.sh).")
app.config['JWT_SECRET_KEY'] = _jwt_secret
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = int(os.getenv('JWT_ACCESS_TOKEN_EXPIRES', 86400))  # 24 hours default
jwt = JWTManager(app)

# Upload size cap (MB). Larger requests get a JSON 413. 0 disables the cap.
MAX_UPLOAD_MB = int(os.getenv('MAX_UPLOAD_MB', '1024'))
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_MB * 1024 * 1024 if MAX_UPLOAD_MB > 0 else None

# Reading files by server-side path is for development/tests only.
ALLOW_LOCAL_PATHS = os.getenv('ALLOW_LOCAL_PATHS', 'false').lower() == 'true'

# Import auth utilities
from auth import verify_user


def _build_session_manager():
    """Build the session infrastructure from environment configuration.

    Returns a tuple ``(session_manager, session_store, df_store)`` so callers can
    also construct a :class:`SessionCleanup` over the same store instances.

    The DataFrame backend is selected by ``DF_STORE_BACKEND`` (default ``disk``):
      - ``disk`` -> :class:`LocalDiskDataFrameStore` (``DF_STORE_DIR`` env driven)
      - ``s3``   -> not yet implemented; the S3 backend is a Phase-2 feature.

    Note: building ``SessionStore()`` only creates a lazy Redis client; it does
    not open a connection here, so this is safe to call at module import even
    when Redis is not running.
    """
    session_store = SessionStore()

    backend = os.getenv('DF_STORE_BACKEND', 'disk').strip().lower()
    if backend == 's3':
        raise NotImplementedError(
            "DF_STORE_BACKEND='s3' is a Phase-2 feature and is not implemented yet. "
            "Use DF_STORE_BACKEND='disk' (the default)."
        )
    # Default / 'disk' backend.
    df_store = LocalDiskDataFrameStore()

    cache = DataFrameCache()
    manager = SessionManager(session_store, df_store, cache)
    return manager, session_store, df_store


# Instantiate the session infrastructure at module import. Redis connects lazily,
# so this does not force a connection even when Redis is unavailable.
session_manager, session_store, df_store = _build_session_manager()
session_cleanup = SessionCleanup(session_store, df_store)

# Start the background cleanup scheduler once per process. Guard against multiple
# starts under the Flask reloader / repeated imports. Registering the job does not
# force a Redis connection (the sweep runs later on its interval).
cleanup_scheduler = None
if not globals().get('_cleanup_scheduler_started'):
    try:
        cleanup_scheduler = start_cleanup_scheduler(session_cleanup)
        _cleanup_scheduler_started = True
    except Exception as _sched_err:  # noqa: BLE001 - never block import on scheduler
        logger.warning(f"Warning: could not start session cleanup scheduler: {_sched_err}")


def validate_required_fields(data, required_fields):
    """Validate that required fields are present in request data"""
    missing_fields = [field for field in required_fields if field not in data]
    if missing_fields:
        return False, f"Missing required fields: {', '.join(missing_fields)}"
    return True, None

def handle_error(error_msg, status_code=500):
    """Standardized error response (the message is shown to the user)."""
    if status_code >= 500:
        logger.error("%s\n%s", error_msg, traceback.format_exc())
    else:
        logger.info("%s -> %s", status_code, error_msg)
    return jsonify({"error": error_msg}), status_code


def internal_error(e, what="Unexpected server error"):
    """500 without internals: details go to the log under a short reference."""
    ref = uuid.uuid4().hex[:8]
    logger.error("[ref %s] %s: %r\n%s", ref, what, e, ''.join(traceback.format_exception(e)))
    return jsonify({"error": f"{what} (reference {ref}). Please try again; if it keeps happening, "
                             f"share this reference with your administrator."}), 500


def handle_storage_error(e):
    """Classify a session/storage exception into the right HTTP response.

    Centralizes the error-handling contract for the ``resolve -> use state ->
    persist`` lifecycle so every migrated endpoint can funnel its generic
    ``except Exception`` through a single place (Requirement 11):

    * Redis unreachable (``redis.exceptions.ConnectionError`` /
      ``TimeoutError``) -> HTTP 503 "Session store unavailable".
    * A session referencing a DataFrame key whose file no longer exists
      (surfaced as :class:`SessionDataExpired`, or a bare ``KeyError`` from the
      store) -> HTTP 400 "Session data expired, please re-upload". When a
      :class:`SessionDataExpired` carries the (already key-cleared) session, the
      stale pointer has been dropped on the in-memory state by the manager.
    * A parquet read/write / other storage IO failure (``OSError`` and
      friends) -> HTTP 500 including the underlying storage error context.
    * Anything else -> HTTP 500 with the error message (unchanged default).

    A Werkzeug ``HTTPException`` (e.g. ``RequestEntityTooLarge`` -> 413 from an
    explicitly configured deployment limit) is re-raised so Flask's registered
    error handlers produce the correct response (the broad ``except Exception``
    in endpoints must not swallow it into a generic 500).
    """
    # Let Flask's own error handlers deal with HTTP exceptions (e.g. 413).
    if isinstance(e, HTTPException):
        raise e

    # Rejected input file -> 400 with every reason listed.
    if isinstance(e, CSVValidationError):
        return jsonify({"error": e.message, "problems": e.problems}), 400
    if isinstance(e, DownloadError):
        return handle_error(str(e), 400)
    if isinstance(e, SourceNotFound):
        return handle_error(str(e), 404)
    if isinstance(e, DataFileRequired):
        return jsonify({
            "error": "Please upload the data file (CSV) this tree was built on. Uploaded data is not "
                     "kept on the server. Expected columns: " + ', '.join(e.expected_columns),
            "needs_data_file": True,
            "expected_columns": e.expected_columns,
            "original_file_name": e.file_name,
        }), 400

    # Redis unreachable -> 503.
    if _REDIS_CONNECTION_ERRORS and isinstance(e, _REDIS_CONNECTION_ERRORS):
        return handle_error("Session store unavailable", 503)

    # Missing DataFrame file -> 400 (expired session data). A bare KeyError is a
    # bug, not an expired session, so it is not mapped here.
    if isinstance(e, SessionDataExpired):
        return handle_error("Session data expired, please re-upload", 400)
    if isinstance(e, SessionBusy):
        return handle_error(str(e), 409)
    if isinstance(e, PermissionError):
        return handle_error(str(e), 403)
    # Our own validation errors carry a message meant for the user.
    if isinstance(e, ValueError):
        return handle_error(str(e), 400)

    # Parquet / filesystem IO failure -> 500 (details only in the log).
    if isinstance(e, (OSError, IOError)):
        return internal_error(e, "Storage error")

    return internal_error(e)


# --------------------------------------------------------------------------- #
# Data loading helpers shared by /api/upload and /api/importTree
# --------------------------------------------------------------------------- #
def _temp_path(suffix):
    """A fresh temporary file path. Callers delete it when done (see local_source)."""
    fd, path = tempfile.mkstemp(prefix='idt_', suffix=suffix)
    os.close(fd)
    return path


def _local_candidates(file_name):
    return [
        file_name,
        os.path.basename(file_name),
        os.path.join(os.getcwd(), file_name),
        os.path.join(os.getcwd(), os.path.basename(file_name)),
    ]


class SourceNotFound(Exception):
    pass


class DownloadError(ValueError):
    """An S3 / URL source could not be fetched (reported to the client as 400)."""


@contextmanager
def local_source(source, suffix):
    """Yield a local path for ``source`` and delete any temporary copy afterwards.

    ``source`` is an uploaded FileStorage, an ``s3://`` path, an ``http(s)://`` URL
    or an existing local path. Uploads and downloads go to a temporary file that
    is removed as soon as the data has been read: uploaded files are never kept
    on the server. Raises ``SourceNotFound`` for a missing local file and
    ``ValueError`` (with a readable message) when a download fails.
    """
    temp = None
    try:
        if hasattr(source, 'save'):
            temp = _temp_path(suffix)
            source.save(temp)
            yield temp
        elif is_s3_path(source):
            temp = _temp_path(suffix)
            check_s3_allowed(source)
            try:
                download_from_s3(source, temp)
            except Exception as e:
                raise DownloadError(f"Failed to download file from S3: {e}")
            yield temp
        elif source.startswith(('http://', 'https://')):
            temp = _temp_path(suffix)
            try:
                response = fetch_public_url(source)
                limit = app.config.get('MAX_CONTENT_LENGTH')
                size = 0
                with open(temp, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        size += len(chunk)
                        if limit and size > limit:
                            raise DownloadError(f"The file at the URL is larger than the {MAX_UPLOAD_MB} MB limit.")
                        f.write(chunk)
            except DownloadError:
                raise
            except Exception as e:
                raise DownloadError(f"Failed to download file from URL: {e}")
            yield temp
        else:
            if not ALLOW_LOCAL_PATHS:
                raise PermissionError("Reading files from a server path is not allowed. Upload the file, "
                                      "or give an http(s):// URL or an s3:// path.")
            for candidate in _local_candidates(source):
                if os.path.exists(candidate):
                    yield candidate
                    break
            else:
                raise SourceNotFound(f"File not found: {source}")
    finally:
        if temp and os.path.exists(temp):
            os.remove(temp)


def source_display_name(source):
    """File name recorded with the tree (informational only; never re-read)."""
    name = getattr(source, 'filename', None) or str(source)
    return name if is_s3_path(name) or name.startswith(('http://', 'https://')) else os.path.basename(name)


def load_csv_source(source, renames=None, notices=None, infer_types=True):
    with local_source(source, '.csv') as path:
        return load_validated_csv(path, renames=renames, notices=notices, infer_types=infer_types)


def check_tree_columns(df, mapper_df, badflag, renames):
    """Problems (list of str) if ``df`` lacks what the saved tree needs."""
    original_of = {new: old for old, new in (renames or {}).items()}
    shown = lambda col: original_of.get(col, col)
    used = mapper_df[mapper_df['datatype'].isin(['numerical', 'categorical'])]
    expected = list(used['column_name'])
    if badflag:
        expected.append(badflag)
    problems = []
    missing = [c for c in expected if c not in df.columns]
    if missing:
        problems.append(
            "The data file is missing column(s) the tree was built with: "
            + ', '.join(f"'{shown(c)}'" for c in missing)
            + ". Columns found in the file: "
            + ', '.join(f"'{shown(c)}'" for c in df.columns) + "."
        )
    for col in used[used['datatype'] == 'numerical']['column_name']:
        if col in df.columns and not pd.api.types.is_numeric_dtype(df[col]):
            values = df[col].dropna()
            bad = values[pd.to_numeric(values, errors='coerce').isna()]
            if not bad.empty:
                examples = ', '.join(repr(str(v)) for v in bad.unique()[:3])
                problems.append(
                    f"Column '{shown(col)}' is numerical in the tree but has non-numeric value(s) "
                    f"in the data file, e.g. {examples}."
                )
    return problems


class DataFileRequired(Exception):
    """A saved tree was imported without the CSV it was built on."""

    def __init__(self, expected_columns, file_name):
        self.expected_columns = expected_columns
        self.file_name = file_name
        super().__init__("data file required")


def _same_value(a, b):
    return str(a).strip() == str(b).strip()


def describe_target(series):
    """Facts about a candidate target used to suggest classification vs regression."""
    values = series.dropna()
    distinct = pd.unique(values)
    numeric = pd.api.types.is_numeric_dtype(series) or pd.to_numeric(values, errors='coerce').notna().all()
    counts = values.astype(str).value_counts()
    info = {
        'distinct_count': int(len(distinct)),
        'missing_count': int(series.isna().sum()),
        'is_numeric': bool(numeric),
        'values': [str(v) for v in counts.index[:20]],
        'suggested_type': None,
        'suggested_event': None,
    }
    if len(distinct) == 2:
        info['suggested_type'] = 0
        as_text = [str(v).strip() for v in counts.index]
        lowered = [v.lower() for v in as_text]
        event_words = ('1', '1.0', 'yes', 'y', 'true', 't', 'bad', 'default', 'event', 'positive', 'fraud', 'churn')
        preferred = [v for v, low in zip(as_text, lowered) if low in event_words]
        # Prefer an obvious event label, otherwise the minority class.
        info['suggested_event'] = preferred[0] if preferred else as_text[-1]
    elif numeric and len(distinct) > 2:
        info['suggested_type'] = 1
    return info


def encode_target(target_values, regression_flag, event_value=None):
    """Target as numbers: 0/1 for classification (1 = ``event_value``), numeric for regression.

    Missing target values stay NaN; callers drop those rows.
    """
    if regression_flag == 1:
        values = pd.to_numeric(target_values, errors='coerce')
        bad = target_values.notna() & values.isna()
        if bad.any():
            examples = ', '.join(repr(str(v)) for v in pd.unique(target_values[bad])[:3])
            raise ValueError(f"A regression target must be numeric; found {examples}. "
                             "Choose Binary Classification for a two-valued target.")
        # Infinite targets would make every average infinite; leave those rows out.
        return values.mask(np.isinf(values)) if pd.api.types.is_float_dtype(values) else values
    distinct = pd.unique(target_values.dropna())
    if len(distinct) != 2:
        shown = ', '.join(repr(str(v)) for v in distinct[:5])
        raise ValueError(f"A classification target must have exactly 2 distinct values; found "
                         f"{len(distinct)} ({shown}{', ...' if len(distinct) > 5 else ''}).")
    if event_value is None or str(event_value) == '':
        as_numbers = pd.to_numeric(pd.Series(distinct), errors='coerce')
        if as_numbers.notna().all() and set(as_numbers) == {0, 1}:
            event_value = 1
        else:
            event_value = distinct[0]  # historical behaviour when no event is chosen
    matches = [v for v in distinct if _same_value(v, event_value) or
               (pd.notna(pd.to_numeric(pd.Series([v]), errors='coerce')[0]) and
                pd.to_numeric(pd.Series([v]), errors='coerce')[0] == pd.to_numeric(pd.Series([event_value]), errors='coerce')[0])]
    if not matches:
        raise ValueError(f"The event value {event_value!r} is not one of the target's values "
                         f"({', '.join(repr(str(v)) for v in distinct)}).")
    event = matches[0]
    encoded = (target_values == event).astype(float)
    return encoded.where(target_values.notna())


def clean_numeric(series):
    """Numeric feature ready for binning: True/False as 1/0, infinite values as missing."""
    if pd.api.types.is_bool_dtype(series):
        return series.astype(int)
    if pd.api.types.is_float_dtype(series):
        return series.mask(np.isinf(series))
    return series


def build_tree_frame(df, feature_columns, badflag, regression_flag, event_value):
    """Features + encoded 'badflag'; rows with a missing target are dropped.

    Returns ``(df_for_tree, warnings)``.
    """
    frame = df[feature_columns].copy()
    for column in feature_columns:
        if pd.api.types.is_float_dtype(frame[column]):
            frame[column] = clean_numeric(frame[column])  # infinite values -> missing
    frame['badflag'] = encode_target(df[badflag], regression_flag, event_value)
    warnings = []
    missing = int(frame['badflag'].isna().sum())
    if missing:
        frame = frame[frame['badflag'].notna()].copy()
        warnings.append(f"{missing} row(s) with a missing target value were left out of the tree.")
    if frame.empty:
        raise ValueError("Every row has a missing target value.")
    if regression_flag != 1:
        frame['badflag'] = frame['badflag'].astype(int)
    return frame, warnings

def store_uploaded_csv(sid, state, df, source, renames, extra=None, notices=None):
    """Persist a freshly validated CSV on the session and build the upload response."""
    state.df_key = session_manager.set_dataframe(sid, state, "df", df)
    state.file_name = source_display_name(source)
    state.original_data_source = state.file_name
    state.column_renames = renames or {}
    state.csv_reader = CSV_READER_VERSION
    session_manager.persist(sid, state)
    rows, columns = df.shape
    body = {
        'rows': rows,
        'columns': columns,
        'columnsList': df.columns.tolist(),
        'sample': df.head().replace({pd.NA: None, pd.NaT: None, np.nan: None}).to_dict(orient='records'),
        'column_renames': renames or {},
        # Automatic fixes made while reading the file (thousands separators,
        # codes kept as text, infinite values treated as missing...).
        'notices': notices or [],
    }
    body.update(extra or {})
    return jsonify(body)


def tree_export_payload(state, file_name):
    return {
        'file_name': file_name,
        'badflag': state.badflag,
        'event_value': state.event_value,
        'regression_flag': state.regression_flag,
        'max_depth': state.max_depth,
        'min_node_split': state.min_node_split,
        'min_leaf_size': state.min_leaf_size,
        'max_branches': state.max_branches,
        'criteria': state.criteria,
        'unique_var': state.unique_var,
        'monotonic': state.monotonic,
        # Columns renamed on import because they clash with internal names
        # (e.g. "count" -> "count_"). Re-applied when this JSON is imported.
        'column_renames': state.column_renames or {},
        # CSV reader the data was loaded with (data_checks.CSV_READER_VERSION);
        # 1 = plain pandas typing, used again when this tree is re-imported.
        'csv_reader': state.csv_reader or 1,
        'mapper': df_to_json_safe(pd.DataFrame(state.df_col)),
        'node_master': df_to_json_safe(pd.DataFrame(state.node_master)),
    }


_UNLOCKED_ENDPOINTS = {'login', 'logout', 'health_check'}


@app.before_request
def _lock_workspace():
    """Serialize the state-changing (POST) requests of one workspace."""
    if request.method != 'POST' or request.endpoint in _UNLOCKED_ENDPOINTS:
        return None
    try:
        verify_jwt_in_request(optional=True)
        sid = session_id_from_jwt()
    except Exception:  # noqa: BLE001 - the endpoint's own @jwt_required answers
        return None
    if not sid:
        return None
    try:
        g.workspace_lock = session_manager.lock(sid)
        g.workspace_lock.__enter__()
    except SessionBusy as e:
        g.workspace_lock = None
        return handle_error(str(e), 409)
    except Exception as e:  # noqa: BLE001 - Redis down etc.
        g.workspace_lock = None
        return handle_storage_error(e)
    return None


@app.teardown_request
def _unlock_workspace(_exc):
    lock = g.pop('workspace_lock', None)
    if lock is not None:
        try:
            lock.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            logger.warning("Could not release a workspace lock", exc_info=True)


def has_children(node_master_df, node_number):
    return bool((node_master_df['parent_node'] == node_number).any())


def require_node(node_master_df, node_number):
    if node_number not in set(node_master_df['node_number']):
        raise ValueError(f"Node {node_number} does not exist in the tree.")
    return node_master_df[node_master_df['node_number'] == node_number].iloc[0]


def normalize_list_values(x):
    """Category values of one branch as a flat list of scalars."""
    if x is None:
        return []
    if isinstance(x, (np.ndarray, pd.Series)):
        return list(x)
    if isinstance(x, list):
        out = []
        for v in x:
            out.extend(list(v) if isinstance(v, (np.ndarray, pd.Series)) else [v])
        return out
    return [x]


def splits_frame(splits_data, variable_name):
    """The client's branches as the DataFrame add_nodes / eval_split expect."""
    if not isinstance(splits_data, list) or len(splits_data) == 0:
        raise ValueError("splits must be a non-empty list")
    df = pd.DataFrame(splits_data)
    for bound in ('lower_bound', 'upper_bound'):
        if bound not in df.columns:
            df[bound] = None
    df['variable'] = variable_name
    if 'missing' not in df.columns:
        df['missing'] = 0
    df['missing'] = pd.to_numeric(df['missing'], errors='coerce').fillna(0).astype(int)
    if 'list_values' not in df.columns:
        df['list_values'] = [[] for _ in range(len(df))]
    else:
        df['list_values'] = df['list_values'].apply(normalize_list_values)
    return df


# Failed logins per username + client address; locked out after too many.
LOGIN_MAX_FAILURES = int(os.getenv('LOGIN_MAX_FAILURES', '10'))
LOGIN_LOCKOUT_SECONDS = int(os.getenv('LOGIN_LOCKOUT_SECONDS', '900'))


def _login_key(username):
    addr = request.headers.get('X-Real-IP') or request.remote_addr or '?'
    return f"loginfail:{username.lower()}:{addr}"


@app.errorhandler(413)
def handle_payload_too_large(error):
    """Return a JSON body for oversized uploads (HTTP 413).

    This handler also covers request-size limits applied outside the app and
    formats the response as JSON."""
    limit = f" (limit {MAX_UPLOAD_MB} MB)" if MAX_UPLOAD_MB > 0 else ""
    return jsonify({"error": f"The file is too large{limit}."}), 413

@app.route('/api/login', methods=['POST'])
def login():
    """Login endpoint - authenticates user and returns JWT token"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        username = data.get('username', '').strip()
        password = data.get('password', '')
        
        if not username or not password:
            return handle_error("Username and password are required", 400)
        
        store = session_manager._session_store
        key = _login_key(username)
        try:
            if store.get_int(key) >= LOGIN_MAX_FAILURES:
                return handle_error("Too many failed login attempts. Please try again in "
                                    f"{LOGIN_LOCKOUT_SECONDS // 60} minutes.", 429)
        except Exception:  # noqa: BLE001 - never block logins because Redis hiccuped
            store = None

        # Verify credentials
        if verify_user(username, password):
            if store is not None:
                store.delete_key(key)
            access_token = create_access_token(identity=username)
            return jsonify({
                'access_token': access_token,
                'username': username,
                'message': 'Login successful'
            })
        if store is not None:
            store.incr_with_ttl(key, LOGIN_LOCKOUT_SECONDS)
        return handle_error("Invalid username or password", 401)

    except Exception as e:
        return internal_error(e, "Login failed")

@app.route('/api/logout', methods=['POST'])
@jwt_required()
def logout():
    """Logout endpoint - purges the user's session + heavy DataFrame files, then
    returns the existing success message. The JWT itself remains stateless."""
    sid = session_id_from_jwt()
    session_manager.purge(sid)
    return jsonify({"message": "Logout successful"})

@app.route('/api/user', methods=['GET'])
@jwt_required()
def get_current_user():
    """Get current authenticated user info"""
    username = get_jwt_identity()
    return jsonify({"username": username})

@app.route('/api/verify', methods=['GET'])
@jwt_required()
def verify_token():
    """Verify JWT token validity"""
    username = get_jwt_identity()
    return jsonify({"valid": True, "username": username})

@app.route('/api/importTree', methods=['POST'])
@jwt_required()
def importTree():
    """Import an existing decision tree from JSON file (or a CSV to start a new one)."""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        data_source = None  # the CSV the tree was built on (required for a tree)
        if 'file' in request.files:
            file = request.files['file']
            if file.filename == '':
                return handle_error("No file selected", 400)
            if file.filename.lower().endswith('.csv'):
                notices = []
                df, renames = load_csv_source(file, notices=notices)
                return store_uploaded_csv(sid, state, df, file, renames,
                                          extra={"is_csv_import": True}, notices=notices)
            try:
                data = json.loads(file.read().decode('utf-8-sig'))
            except (UnicodeDecodeError, json.JSONDecodeError) as e:
                return handle_error(f"The tree file is not valid JSON: {e}", 400)
            data_file = request.files.get('data')
            if data_file is not None and data_file.filename:
                if not data_file.filename.lower().endswith('.csv'):
                    return handle_error("The data file must be a .csv file.", 400)
                data_source = data_file
        else:
            data = request.get_json()
            if not data:
                return handle_error("No JSON data provided", 400)
            is_valid, error_msg = validate_required_fields(data, ["file_name"])
            if not is_valid:
                return handle_error(error_msg, 400)

            file_name = data.get("file_name")
            data_source = data.get("data_file") or None
            try:
                if file_name.lower().endswith('.csv'):
                    notices = []
                    df, renames = load_csv_source(file_name, notices=notices)
                    return store_uploaded_csv(sid, state, df, file_name, renames,
                                              extra={"is_csv_import": True}, notices=notices)
                with local_source(file_name, '.json') as path:
                    with open(path, "r", encoding="utf-8-sig") as f:
                        data = json.load(f)
            except SourceNotFound as e:
                return handle_error(str(e), 404)
            except json.JSONDecodeError as e:
                return handle_error(f"The tree file is not valid JSON: {e}", 400)

        if not isinstance(data, dict) or 'node_master' not in data or 'mapper' not in data:
            return handle_error("The JSON file is not a saved decision tree (missing 'mapper' / 'node_master').", 400)

        saved_renames = data.get("column_renames") or {}
        if not isinstance(saved_renames, dict):
            return handle_error("'column_renames' in the JSON file must be an object of old -> new names.", 400)
        df_col_df = pd.DataFrame(data.get("mapper"))
        if 'column_name' not in df_col_df.columns or 'datatype' not in df_col_df.columns:
            return handle_error("The tree file's 'mapper' must list column_name and datatype.", 400)
        badflag = data.get("badflag")
        df_col_small = df_col_df[df_col_df['datatype'].isin(['numerical', 'categorical'])]

        # Uploaded data is not kept on the server, so the user re-uploads the CSV
        # the tree was built on. Without it, tell the client which columns we need.
        if data_source is None:
            original_of = {new: old for old, new in saved_renames.items()}
            expected = [original_of.get(c, c) for c in list(df_col_small['column_name']) + ([badflag] if badflag else [])]
            raise DataFileRequired(expected, data.get("file_name"))

        # Renames recorded in the JSON are applied first so the mapper and node
        # rules (which use the renamed columns) line up with the data.
        try:
            # Trees saved before the current CSV reader keep the old typing so their
            # category values and bounds still match the data.
            reader_version = data.get("csv_reader")
            infer_types = isinstance(reader_version, int) and reader_version >= CSV_READER_VERSION
            df, applied_renames = load_csv_source(data_source, renames=saved_renames, infer_types=infer_types)
        except SourceNotFound as e:
            return handle_error(str(e), 404)
        problems = check_tree_columns(df, df_col_df, badflag, saved_renames)
        if problems:
            raise CSVValidationError(problems)

        # Load tree configuration
        state.file_name = source_display_name(data_source)
        state.original_data_source = state.file_name
        state.badflag = badflag
        state.event_value = None if data.get("event_value") in (None, '') else str(data.get("event_value"))
        state.regression_flag = int(data.get("regression_flag", state.regression_flag or 0) or 0)
        state.max_depth = data.get("max_depth", 5)
        state.min_node_split = data.get("min_node_split", 500)
        state.min_leaf_size = data.get("min_leaf_size", 100)
        state.max_branches = data.get("max_branches", 5)
        state.criteria = data.get("criteria", "entropy")
        state.unique_var = data.get("unique_var", 0)
        state.monotonic = data.get("monotonic", 0)
        state.df_col = df_to_json_safe(df_col_df)
        node_master_read = pd.DataFrame(data.get("node_master"))
        state.column_renames = {**saved_renames, **applied_renames}
        state.csv_reader = CSV_READER_VERSION if infer_types else 1

        df_for_tree, import_warnings = build_tree_frame(
            df, list(df_col_small.column_name), state.badflag, state.regression_flag, state.event_value)

        # Check if variables in node_master exist in the dataset
        if 'variable' in node_master_read.columns:
            node_variables = node_master_read['variable'].dropna().unique()
            missing_vars = [var for var in node_variables if var not in df_for_tree.columns and var not in ['Parent', '']]
            if missing_vars:
                return handle_error(f"Variables in tree not found in data: {missing_vars}. Available columns: {list(df_for_tree.columns)}", 400)

        state.df_key = session_manager.set_dataframe(sid, state, "df", df)
        state.df_for_tree_key = session_manager.set_dataframe(sid, state, "df_for_tree", df_for_tree)

        feature_columns = df_col_small['column_name'].tolist()
        available_features = [col for col in feature_columns if col in df_for_tree.columns]
        if available_features:
            state.X_col = list(available_features)
        elif state.badflag in df_for_tree.columns:
            state.X_col = list(df_for_tree.drop([state.badflag], axis=1).columns)
        else:
            state.X_col = list(df_for_tree.columns)

        state.node_master = df_to_json_safe(node_master_read)
        session_manager.persist(sid, state)

        # Every split must replay cleanly on this data (raises with the reason if not).
        create_node_datasets(df_for_tree, df_col_df, node_master_read)

        return jsonify({"node_master": df_to_json_safe(node_master_read),
                        "column_renames": state.column_renames,
                        "warnings": import_warnings})

    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/getImportDiagnostics', methods=['GET'])
@jwt_required()
def getImportDiagnostics():
    """Get diagnostic information about the imported tree data"""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.df_key is None:
            return handle_error("No data available. Please import a tree first.", 400)

        df = session_manager.active_df(state)
        if df is None:
            return handle_error("No data available. Please import a tree first.", 400)
        
        # Get sample records (first 5 rows)
        sample_records = df.head(5).replace({pd.NA: None, pd.NaT: None, np.nan: None}).to_dict(orient='records')
        
        # Get column information
        columns_info = []
        for col in df.columns:
            dtype = str(df[col].dtype)
            unique_count = df[col].nunique()
            columns_info.append({
                'column_name': col,
                'datatype': dtype,
                'unique_values': unique_count,
                'sample_values': df[col].head(3).replace({pd.NA: None, pd.NaT: None, np.nan: None}).tolist()
            })
        
        # Get mapper information
        mapper_info = []
        if state.df_col is not None:
            for row in pd.DataFrame(state.df_col).to_dict('records'):
                mapper_info.append({
                    'column_name': row['column_name'],
                    'datatype': row['datatype']
                })
        
        df_for_tree = (
            session_manager.active_df_for_tree(state)
            if state.df_for_tree_key else None
        )
        diagnostics = {
            'dataset_info': {
                'rows': df.shape[0],
                'columns': df.shape[1],
                'sample_records': sample_records
            },
            'target_variable': state.badflag,
            'columns_info': columns_info,
            'mapper_info': mapper_info,
            'hyperparameters': {
                'max_depth': state.max_depth,
                'min_node_split': state.min_node_split,
                'min_leaf_size': state.min_leaf_size,
                'max_branches': state.max_branches,
                'criteria': state.criteria,
                'unique_var': state.unique_var,
                'monotonic': state.monotonic,
                'regression_flag': state.regression_flag
            },
            'feature_columns': list(state.X_col) if state.X_col else [],
            'df_for_tree_shape': df_for_tree.shape if df_for_tree is not None else None
        }
        
        return jsonify(diagnostics)
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/upload', methods=['POST'])
@jwt_required()
def upload_csv():
    """Upload, validate and store a CSV file (multipart upload, s3://, http(s):// or path)."""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if request.files:
            uploaded_file = request.files.get('file')
            if not uploaded_file:
                return handle_error("No file provided in upload", 400)
            if not uploaded_file.filename.lower().endswith('.csv'):
                return handle_error("Only CSV files are allowed", 400)
            source = uploaded_file
        else:
            data = request.get_json()
            if not data:
                return handle_error("No JSON data provided", 400)
            is_valid, error_msg = validate_required_fields(data, ["file"])
            if not is_valid:
                return handle_error(error_msg, 400)
            source = data.get("file")

        notices = []
        try:
            df, renames = load_csv_source(source, notices=notices)
        except SourceNotFound as e:
            return handle_error(str(e), 404)
        return store_uploaded_csv(sid, state, df, source, renames, notices=notices)

    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/setTarget', methods=['POST'])
@jwt_required()
def setTarget():
    """Set target variable for the decision tree"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["target"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        target = data.get("target")
        try:
            regression_flag = 1 if int(data.get("regression_flag") or 0) == 1 else 0
        except (TypeError, ValueError):
            return handle_error("regression_flag must be 0 or 1", 400)
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        # Validate target exists in dataframe
        df = session_manager.active_df(state)
        if df is None:
            return handle_error("No data loaded. Please upload a file first.", 400)
        
        if target not in df.columns:
            return handle_error(f"Target variable '{target}' not found in data", 400)

        event_value = data.get("event_value")
        event_value = None if event_value is None or str(event_value) == '' else str(event_value)
        # Fail now (with a clear message) rather than later in data setup.
        encoded = encode_target(df[target], regression_flag, event_value)
        warnings = []
        missing = int(df[target].isna().sum())
        if missing:
            warnings.append(f"{missing} row(s) have no target value; they will be left out of the tree.")

        state.badflag = target
        state.regression_flag = regression_flag
        state.event_value = event_value
        session_manager.persist(sid, state)

        body = {"message": f"Target variable set to {target}", "warnings": warnings}
        if regression_flag == 0:
            body["event_rate"] = float(encoded.mean())
        return jsonify(body)

    except Exception as e:
        return handle_storage_error(e)


@app.route('/api/targetInfo', methods=['POST'])
@jwt_required()
def targetInfo():
    """Facts about a candidate target over the whole file (not just the preview rows)."""
    try:
        data = request.get_json() or {}
        target = data.get("target")
        state = session_manager.resolve(session_id_from_jwt())
        df = session_manager.active_df(state)
        if df is None:
            return handle_error("No data loaded. Please upload a file first.", 400)
        if target not in df.columns:
            return handle_error(f"Target variable '{target}' not found in data", 400)
        return jsonify(describe_target(df[target]))
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/getRegressionFlag', methods=['GET'])
@jwt_required()
def getRegressionFlag():
    """Return current regression/classification mode flag"""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)
        return jsonify({"regression_flag": state.regression_flag})
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/getTypes', methods=['GET'])
@jwt_required()
def getTypes():
    """Get data types for all columns except target variable"""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        df = session_manager.active_df(state)
        if df is None:
            return handle_error("No data loaded. Please upload a file first.", 400)
        
        if state.badflag is None:
            return handle_error("No target variable set. Please set target variable first.", 400)
        
        col_types = {
            col: classify_dtype(df.drop(state.badflag, axis=1)[col].dtype) 
            for col in df.drop(state.badflag, axis=1).columns
        }
        
        return jsonify(col_types)
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/getDropSuggestions', methods=['GET'])
@jwt_required()
def getDropSuggestions():
    """Variables that should probably be dropped: ID / primary-key-like or zero variance."""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)
        df = session_manager.active_df(state)
        if df is None:
            return handle_error("No data loaded. Please upload a file first.", 400)
        if state.badflag is None:
            return handle_error("No target variable set. Please set target variable first.", 400)
        return jsonify({"suggestions": suggest_drops(df, exclude=(state.badflag,))})
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/keepVar', methods=['POST'])
@jwt_required()
def keepVar():
    """Select variables to keep for tree building"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        df = session_manager.active_df(state)
        if df is None:
            return handle_error("No data loaded. Please upload a file first.", 400)
        
        if state.badflag is None:
            return handle_error("No target variable set. Please set target variable first.", 400)
        
        invalid = {k: v for k, v in data.items() if v not in ('numerical', 'categorical', 'drop')}
        if invalid:
            return handle_error(f"Invalid data type(s): {invalid}. Use numerical, categorical or drop.", 400)
        unknown = [k for k in data if k not in df.columns]
        if unknown:
            return handle_error(f"Unknown column(s): {unknown}", 400)
        df_col = pd.DataFrame(list(data.items()), columns=['column_name', 'datatype'])
        # Persist the mapper as JSON-serializable rows on the session.
        state.df_col = df_col.to_dict('records')
        
        df_col_small = df_col[df_col['datatype'].isin(['numerical', 'categorical'])]
        if df_col_small.empty:
            return handle_error("Every variable is set to drop. Keep at least one predictor.", 400)
        
        # Convert to list to ensure proper column selection
        feature_columns = df_col_small['column_name'].tolist()
        
        df_for_tree = df[feature_columns].copy()

        # Numerical predictors must actually be numeric for the binning code.
        for column in df_col_small[df_col_small['datatype'] == 'numerical']['column_name']:
            if not pd.api.types.is_numeric_dtype(df_for_tree[column]):
                converted = pd.to_numeric(df_for_tree[column], errors='coerce')
                bad = df_for_tree[column][converted.isna() & df_for_tree[column].notna()]
                if not bad.empty:
                    return handle_error(
                        f"Variable '{column}' is set to numerical but has non-numeric values "
                        f"(e.g. {bad.astype(str).head(3).tolist()}). Set it to categorical instead.", 400)
                df_for_tree[column] = converted
            df_for_tree[column] = clean_numeric(df_for_tree[column])

        # Target as 0/1 (or numeric); rows without a target are left out.
        df_for_tree['badflag'] = encode_target(df[state.badflag], state.regression_flag, state.event_value)
        missing_target = int(df_for_tree['badflag'].isna().sum())
        df_for_tree = df_for_tree[df_for_tree['badflag'].notna()].copy()
        if df_for_tree.empty:
            return handle_error("Every row has a missing target value.", 400)
        if state.regression_flag != 1:
            df_for_tree['badflag'] = df_for_tree['badflag'].astype(int)

        # Persist the processed heavy frame to the DataFrameStore.
        state.df_for_tree_key = session_manager.set_dataframe(sid, state, "df_for_tree", df_for_tree)
        state.X_col = feature_columns
        session_manager.persist(sid, state)

        warnings = [f"{missing_target} row(s) with a missing target value were left out of the tree."] if missing_target else []
        return jsonify({'columnsList': df_for_tree.columns.tolist(), 'warnings': warnings})
    
    except Exception as e:
        return handle_storage_error(e)

def _int_param(data, key, default, minimum, maximum=None):
    value = data.get(key, default)
    try:
        if isinstance(value, bool) or float(value) != int(float(value)):
            raise ValueError
        value = int(float(value))
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a whole number (got {value!r})")
    if value < minimum or (maximum is not None and value > maximum):
        upper = f" and {maximum}" if maximum is not None else ""
        raise ValueError(f"{key} must be {'between ' + str(minimum) + upper if maximum is not None else 'at least ' + str(minimum)} (got {value})")
    return value


@app.route('/api/defineHP', methods=['POST'])
@jwt_required()
def defineHP():
    """Define (and validate) hyperparameters for the decision tree."""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)
        data = request.get_json(silent=True) or {}

        try:
            max_depth = _int_param(data, "max_depth", 5, 1, MAX_DEPTH_LIMIT)
            min_node_split = _int_param(data, "min_node_split", 500, 2)
            min_leaf_size = _int_param(data, "min_leaf_size", 100, 1)
            max_branches = _int_param(data, "max_branches", 5, 2, MAX_BRANCHES_LIMIT)
            unique_var = _int_param(data, "unique_var", 0, 0, 1)
            monotonic = _int_param(data, "monotonic", 0, 0, 1)
        except ValueError as e:
            return handle_error(str(e), 400)

        criteria = str(data.get("criteria", "entropy")).strip().lower()
        if state.regression_flag == 1:
            criteria = "rmse"  # regression trees always minimise RMSE
        elif criteria not in ("entropy", "gini"):
            return handle_error("criteria must be 'entropy' or 'gini' for classification", 400)

        state.max_depth = max_depth
        state.min_node_split = min_node_split
        state.min_leaf_size = min_leaf_size
        state.max_branches = max_branches
        state.criteria = criteria
        state.unique_var = unique_var
        state.monotonic = monotonic
        session_manager.persist(sid, state)

        body = {
            'max_depth': state.max_depth,
            'min_node_split': state.min_node_split,
            'min_leaf_size': state.min_leaf_size,
            'max_branches': state.max_branches,
            'criteria': state.criteria,
            'unique_var': state.unique_var,
            'monotonic': state.monotonic
        }
        warnings = []
        if min_node_split < 2 * min_leaf_size:
            warnings.append(
                f"Min Node Split ({min_node_split}) is less than 2 x Min Leaf Size ({2 * min_leaf_size}); "
                "nodes smaller than that can never be split into valid leaves."
            )
        if warnings:
            body['warnings'] = warnings
        return jsonify(body)

    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/initTree', methods=['POST'])
@jwt_required()
def initTree():
    """Initialize decision tree with root node"""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        df_for_tree = session_manager.active_df_for_tree(state)
        if df_for_tree is None:
            return handle_error("No processed data available. Please complete data setup first.", 400)

        X_col, node_master, node_datasets = init_setup(
            df_for_tree, 'badflag', state.max_depth,
            state.min_node_split, state.min_leaf_size, state.max_branches
        )

        # node_datasets is rederivable and intentionally not persisted.
        state.X_col = list(X_col)
        state.node_master = df_to_json_safe(node_master)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/autoTree', methods=['POST'])
@jwt_required()
def autoTree():
    """Train entire tree automatically"""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        df_for_tree = session_manager.active_df_for_tree(state)
        if df_for_tree is None:
            return handle_error("No processed data available. Please complete data setup first.", 400)

        node_master, node_datasets = build_tree(
            df_for_tree, 'badflag', state.max_depth,
            state.min_node_split, state.min_leaf_size,
            state.max_branches, pd.DataFrame(state.df_col), state.regression_flag,
            state.monotonic, state.unique_var, state.criteria
        )

        state.X_col = [c for c in df_for_tree.columns if c != 'badflag']
        state.node_master = df_to_json_safe(node_master)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/delSubTree', methods=['POST'])
@jwt_required()
def delSubTree():
    """Delete subtree starting from specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_master_df = pd.DataFrame(state.node_master)
        node_datasets = session_manager.node_datasets_for(state)

        require_node(node_master_df, node_number)
        node_master_df, node_datasets = del_subtree(
            node_master_df, node_datasets, node_number
        )
        # The node is now open for splitting again (not a final leaf).
        node_master_df.loc[node_master_df['node_number'] == node_number, 'leaf_flag'] = 0

        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master_df)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/autoTrainSubTree', methods=['POST'])
@jwt_required()
def autoTrainSubTree():
    """Automatically train subtree from specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_master_df = pd.DataFrame(state.node_master)

        # Check if the node exists in node_master
        if node_number not in node_master_df['node_number'].values:
            return handle_error(f"Node {node_number} not found in tree", 400)

        # Check if required state variables are set
        if state.df_for_tree_key is None:
            return handle_error("Data for tree not available", 400)
        if state.X_col is None:
            return handle_error("Feature columns not defined", 400)
        if state.df_col is None:
            return handle_error("Column mapping not available", 400)

        df_for_tree = session_manager.active_df_for_tree(state)
        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        # Replace any existing subtree in the same request, so a failure leaves
        # the tree unchanged.
        if has_children(node_master_df, node_number):
            node_master_df, node_datasets = del_subtree(node_master_df, node_datasets, node_number)
        node_master_df.loc[node_master_df['node_number'] == node_number, 'leaf_flag'] = 0
        node_master_df, node_datasets = build_tree_node(
            df_for_tree, 'badflag', state.max_depth,
            state.min_node_split, state.min_leaf_size,
            state.max_branches, node_number, state.X_col,
            node_master_df, node_datasets, df_col_df, state.regression_flag,
            state.monotonic, state.unique_var, state.criteria
        )

        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master_df)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/findSplit', methods=['POST'])
@jwt_required()
def findSplit():
    """Find best split for specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_master_df = pd.DataFrame(state.node_master)
        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        node = require_node(node_master_df, node_number)
        if has_children(node_master_df, node_number):
            if not data.get("replace"):
                return handle_error(f"Node {node_number} is already split. Delete its subtree first "
                                    "(or confirm replacing it).", 409)
            node_master_df, node_datasets = del_subtree(node_master_df, node_datasets, node_number)
        if float(node['level']) >= float(state.max_depth):
            return handle_error(f"Node {node_number} is at the maximum depth ({state.max_depth}). "
                                "Increase Max Depth in the tree attributes to split it.", 400)
        if float(node['count']) < float(state.min_node_split):
            return handle_error(f"Node {node_number} has {int(node['count'])} records, fewer than the "
                                f"minimum to split ({state.min_node_split}).", 400)
        var_list = track_parents(node_master_df, node_number) if state.unique_var == 1 else []
        node_master_df, node_datasets = split_node(
            node_number, state.min_leaf_size, state.max_branches,
            state.max_depth, state.min_node_split, state.X_col,
            node_master_df, node_datasets, 'badflag', df_col_df, state.regression_flag,
            state.monotonic, var_list, state.criteria
        )

        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master_df)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/findVar', methods=['POST'])
@jwt_required()
def findVar():
    """Find top variables for splitting at specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        if state.regression_flag == 0:
            top_vars = find_var(
                node_number, node_datasets, state.X_col,
                'badflag', df_col_df
            )
        else:
            top_vars = find_var_regression(
                node_number, node_datasets, state.X_col,
                'badflag', df_col_df
            )

        if state.unique_var == 1:
            used = set(track_parents(pd.DataFrame(state.node_master), node_number))
            top_vars = top_vars[~top_vars['variable'].isin(used)]
        return jsonify({"top_vars": df_to_json_safe(top_vars)})
    
    except Exception as e:
        return handle_storage_error(e)

def _variable_info(node_datasets, node_number, variable_name, mapper):
    node_rows = node_datasets[node_datasets['node_number'] == node_number]
    missing = node_rows[variable_name].isna()
    events = node_rows.loc[missing, 'badflag'].sum()
    count = int(missing.sum())
    return {
        "var_type": extract_dtype(variable_name, mapper),
        "missing_count": count,
        "missing_event_rate": float(events / count) if count else 0.0,
        "node_count": int(len(node_rows)),
    }


@app.route('/api/variableInfo', methods=['POST'])
@jwt_required()
def variableInfo():
    """Type of a variable and how many of a node's records are missing it."""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        is_valid, error_msg = validate_required_fields(data, ["node_number", "variable_name"])
        if not is_valid:
            return handle_error(error_msg, 400)
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)
        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)
        variable_name = data.get("variable_name")
        if variable_name not in (state.X_col or []):
            return handle_error(f"Variable '{variable_name}' is not one of the tree's predictors", 400)
        require_node(pd.DataFrame(state.node_master), data.get("node_number"))
        node_datasets = session_manager.node_datasets_for(state)
        return jsonify(_variable_info(node_datasets, data.get("node_number"), variable_name, pd.DataFrame(state.df_col)))
    except Exception as e:
        return handle_storage_error(e)


@app.route('/api/bestSplit', methods=['POST'])
@jwt_required()
def bestSplit():
    """Find best split for specified variable at specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number", "variable_name"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        variable_name = data.get("variable_name")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        if variable_name not in (state.X_col or []):
            return handle_error(f"Variable '{variable_name}' is not one of the tree's predictors", 400)

        if state.regression_flag == 1:
            df_out = best_split_regression(
                node_number, node_datasets, state.X_col,
                'badflag', variable_name, state.min_leaf_size,
                state.max_branches, df_col_df, state.monotonic
            )
        else:
            df_out = best_split(
                node_number, node_datasets, state.X_col,
                'badflag', variable_name, state.min_leaf_size,
                state.max_branches, df_col_df, state.monotonic, state.criteria
            )

        body = {"best_split": df_to_json_safe(df_out)}
        body.update(_variable_info(node_datasets, node_number, variable_name, df_col_df))
        return jsonify(body)
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/evalSplit', methods=['POST'])
@jwt_required()
def evalSplit():
    """Evaluate provided splits for specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number", "variable_name", "splits"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        variable_name = data.get("variable_name")
        splits_data = data.get("splits")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        if variable_name not in (state.X_col or []):
            return handle_error(f"Variable '{variable_name}' is not one of the tree's predictors", 400)
        if not isinstance(splits_data, list) or len(splits_data) == 0:
            return handle_error("splits must be a non-empty list", 400)
        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        df = splits_frame(splits_data, variable_name)
        
        df_out = eval_split(node_number, node_datasets, 'badflag', df, df_col_df)
        
        return jsonify({"eval_split": df_to_json_safe(df_out)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/addNode', methods=['POST'])
@jwt_required()
def addNode():
    """Add new nodes based on provided splits"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number", "variable_name", "splits"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        variable_name = data.get("variable_name")
        splits_data = data.get("splits")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        if variable_name not in (state.X_col or []):
            return handle_error(f"Variable '{variable_name}' is not one of the tree's predictors", 400)
        if not isinstance(splits_data, list) or len(splits_data) == 0:
            return handle_error("splits must be a non-empty list", 400)
        node_master_df = pd.DataFrame(state.node_master)
        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        df = splits_frame(splits_data, variable_name)
        require_node(node_master_df, node_number)
        if has_children(node_master_df, node_number):
            if not data.get("replace"):
                return handle_error(f"Node {node_number} is already split. Delete its subtree first "
                                    "(or confirm replacing it).", 409)
            # Same request: if the new split is rejected, the old one stays.
            node_master_df, node_datasets = del_subtree(node_master_df, node_datasets, node_number)

        try:
            node_master_df, node_datasets = add_nodes(
                df, node_number, state.max_depth, state.min_node_split,
                0, node_master_df, node_datasets, 'badflag', df_col_df, validate=True
            )
        except ValueError as e:
            return handle_error(str(e), 400)

        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)

        return jsonify({"success": True, "message": "Nodes added successfully", "node_master": df_to_json_safe(node_master_df)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/copyNode', methods=['POST'])
@jwt_required()
def copyNode():
    """Copy subtree from one node to another"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["from_node", "to_node"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        from_node = data.get("from_node")
        to_node = data.get("to_node")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_master_df = pd.DataFrame(state.node_master)
        node_datasets = session_manager.node_datasets_for(state)
        df_col_df = pd.DataFrame(state.df_col)

        try:
            node_master_df, node_datasets = copy_node_wrapper(
                from_node, to_node, node_master_df, node_datasets,
                state.max_depth, state.min_node_split, 'badflag', df_col_df
            )
        except ValueError as e:
            return handle_error(str(e), 400)

        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master_df)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/restoreTree', methods=['POST'])
@jwt_required()
def restoreTree():
    """Put back an earlier version of the tree (Undo). Splits are replayed on the data first."""
    try:
        data = request.get_json() or {}
        rows = data.get("node_master")
        if not isinstance(rows, list) or not rows:
            return handle_error("node_master must be a non-empty list", 400)
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)
        if state.node_master is None or state.df_for_tree_key is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)
        node_master_df = pd.DataFrame(rows)
        needed = {'node_number', 'parent_node', 'level', 'branch', 'variable', 'lower_bound',
                  'upper_bound', 'list_values', 'missing', 'count', 'events', 'leaf_flag'}
        if not needed.issubset(node_master_df.columns):
            return handle_error(f"node_master is missing columns: {sorted(needed - set(node_master_df.columns))}", 400)
        allowed = set(state.X_col or []) | {'Parent', ''}
        unknown = sorted(set(node_master_df['variable'].dropna()) - allowed)
        if unknown:
            return handle_error(f"Unknown variable(s) in the tree: {unknown}", 400)
        df_for_tree = session_manager.active_df_for_tree(state)
        _, node_datasets = create_node_datasets(df_for_tree, pd.DataFrame(state.df_col), node_master_df)
        actual = node_datasets.groupby('node_number').size()
        leaves = node_master_df[~node_master_df['node_number'].isin(node_master_df['parent_node'])]
        for _, leaf in leaves.iterrows():
            if int(actual.get(leaf['node_number'], 0)) != int(leaf['count']):
                return handle_error("This tree version does not match the current data.", 400)
        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)
        return jsonify({"node_master": state.node_master})
    except Exception as e:
        return handle_storage_error(e)


@app.route('/api/labelNode', methods=['POST'])
@jwt_required()
def labelNode():
    """Add label to specified node"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["node_number", "label"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        node_number = data.get("node_number")
        label = data.get("label")
        
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None:
            return handle_error("No tree initialized. Please initialize tree first.", 400)

        node_master_df = pd.DataFrame(state.node_master)
        node_master_df = add_label(node_number, label, node_master_df)

        state.node_master = df_to_json_safe(node_master_df)
        session_manager.persist(sid, state)

        return jsonify({"node_master": df_to_json_safe(node_master_df)})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/exportTree', methods=['GET', 'POST'])
@jwt_required()
def exportTree():
    """Export current tree state as JSON. Optionally upload to S3 if s3_path is provided."""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None:
            return handle_error("No tree to export. Please initialize tree first.", 400)
        
        # Check if S3 path is provided
        s3_path = None
        if request.method == 'POST':
            data = request.get_json()
            if data and 's3_path' in data:
                s3_path = data.get('s3_path')
        
        # If S3 path provided, upload to S3
        if s3_path:
            if not is_s3_path(s3_path):
                return handle_error("Invalid S3 path format. Expected format: s3://bucket/key", 400)
            
            # Create temporary file with export data
            import tempfile
            with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp_file:
                export_data = tree_export_payload(state, state.original_data_source or state.file_name)
                json.dump(export_data, tmp_file, indent=2)
                tmp_path = tmp_file.name
            
            try:
                # Upload to S3
                upload_to_s3(tmp_path, s3_path)
                os.unlink(tmp_path)  # Clean up temp file
                return jsonify({
                    'message': f'Tree exported successfully to {s3_path}',
                    's3_path': s3_path,
                    'export_data': export_data
                })
            except Exception as e:
                os.unlink(tmp_path)  # Clean up temp file on error
                return handle_error(f"Failed to upload to S3: {str(e)}", 500)
        
        # Return JSON response
        return jsonify(tree_export_payload(state, state.file_name))
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/downloadTree', methods=['GET', 'POST'])
@jwt_required()
def downloadTree():
    """Download current tree state as JSON file. Optionally upload to S3 if s3_path is provided."""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None:
            return handle_error("No tree to download. Please initialize tree first.", 400)
        
        # Check if S3 path is provided
        s3_path = None
        if request.method == 'POST':
            data = request.get_json()
            if data and 's3_path' in data:
                s3_path = data.get('s3_path')
        elif request.method == 'GET':
            s3_path = request.args.get('s3_path')
        
        # Use original data source if available
        data = tree_export_payload(state, state.original_data_source or state.file_name)
        
        # If S3 path provided, upload to S3
        if s3_path:
            if not is_s3_path(s3_path):
                return handle_error("Invalid S3 path format. Expected format: s3://bucket/key", 400)
            
            # Create temporary file with export data
            import tempfile
            with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp_file:
                json.dump(data, tmp_file, indent=2)
                tmp_path = tmp_file.name
            
            try:
                # Upload to S3
                upload_to_s3(tmp_path, s3_path)
                os.unlink(tmp_path)  # Clean up temp file
                return jsonify({
                    'message': f'Tree downloaded successfully to {s3_path}',
                    's3_path': s3_path
                })
            except Exception as e:
                os.unlink(tmp_path)  # Clean up temp file on error
                return handle_error(f"Failed to upload to S3: {str(e)}", 500)
        
        # Return file download
        json_str = json.dumps(data, indent=2)
        response = Response(
            json_str,
            mimetype="application/json",
            headers={"Content-Disposition": "attachment;filename=tree_export.json"}
        )
        return response
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/getTreeData', methods=['GET'])
@jwt_required()
def getTreeData():
    """Get current tree data"""
    try:
        sid = session_id_from_jwt()
        state = session_manager.resolve(sid)

        if state.node_master is None:
            return handle_error("No tree data available. Please build a tree first.", 400)

        # state.node_master is already a JSON-safe list of records. The renames
        # let code exports use the original column names.
        return jsonify({"node_master": state.node_master,
                        "column_renames": state.column_renames or {}})
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/uploadFileToS3', methods=['POST'])
@jwt_required()
def uploadFileToS3():
    """Upload file content to S3"""
    try:
        data = request.get_json()
        if not data:
            return handle_error("No JSON data provided", 400)
        
        # Validate required fields
        is_valid, error_msg = validate_required_fields(data, ["content", "filename", "s3_path"])
        if not is_valid:
            return handle_error(error_msg, 400)
        
        content = data.get("content")
        filename = data.get("filename")
        content_type = data.get("content_type", "text/plain")
        s3_path = data.get("s3_path")
        
        # Validate S3 path
        if not is_s3_path(s3_path):
            return handle_error("Invalid S3 path format. Expected format: s3://bucket/key", 400)
        
        # Create temporary file with content
        import tempfile
        import base64
        
        # Handle base64 content for binary files (images)
        if content_type.startswith('image/'):
            # Content is base64 encoded, decode it first
            try:
                # Remove data URL prefix if present
                if ',' in content:
                    base64_content = content.split(',')[1]
                else:
                    base64_content = content
                decoded_content = base64.b64decode(base64_content)
                with tempfile.NamedTemporaryFile(mode='wb', suffix=f"_{filename}", delete=False) as tmp_file:
                    tmp_file.write(decoded_content)
                    tmp_path = tmp_file.name
            except Exception as e:
                return handle_error(f"Invalid base64 content: {str(e)}", 400)
        else:
            # Regular text content
            with tempfile.NamedTemporaryFile(mode='w', suffix=f"_{filename}", delete=False, encoding='utf-8') as tmp_file:
                tmp_file.write(content)
                tmp_path = tmp_file.name
        
        try:
            # Upload to S3
            upload_to_s3(tmp_path, s3_path)
            os.unlink(tmp_path)  # Clean up temp file
            return jsonify({
                'message': f'File uploaded successfully to {s3_path}',
                's3_path': s3_path
            })
        except Exception as e:
            os.unlink(tmp_path)  # Clean up temp file on error
            return handle_error(f"Failed to upload to S3: {str(e)}", 500)
    
    except Exception as e:
        return handle_storage_error(e)

@app.route('/api/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({"status": "healthy", "message": "Decision Tree API is running"})

if __name__ == "__main__":
    # Development server only
    debug_mode = os.getenv('FLASK_DEBUG', 'False').lower() == 'true'
    port = int(os.getenv('FLASK_PORT', '5000'))
    app.run(debug=debug_mode, host='0.0.0.0', port=port)
