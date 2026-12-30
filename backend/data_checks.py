"""Input-file checks for uploaded / imported CSV data.

* ``validate_csv_header``  - reject blank / duplicate / unsafe column names using
  the raw header (pandas silently renames blanks to ``Unnamed: 0`` and
  duplicates to ``a.1``, so the check must run before ``read_csv``).
* ``validate_cell_values`` - reject text cells that could act as spreadsheet
  formulas or script payloads once the data is exported again.
* ``sanitize_column_names`` - rename columns that collide with the internal
  column names the tree algorithms add to working DataFrames.
* ``suggest_drops``         - flag ID / primary-key-like and zero-variance
  variables so the UI can pre-select "drop" for them.
* ``assert_public_url``     - refuse to fetch URLs that resolve to private,
  loopback or link-local addresses (e.g. the EC2 metadata service).
"""

from __future__ import annotations

import csv
import io
import ipaddress
import os
import re
import socket
from urllib.parse import urlparse

import numpy as np
import pandas as pd

# Columns that the tree code adds to (or expects in) its working DataFrames.
# A feature with one of these names would be silently overwritten or break a
# groupby/merge, so it is renamed on import by appending "_".
RESERVED_COLUMNS = frozenset({
    'node_number', 'parent_node', 'badflag', 'var_key', 'bins', 'count', 'sum',
    'variable', 'group', 'scenario', 'average', 'se', 'events', 'all_records',
    'event_rate', 'non_events', 'events_pct', 'nonevent_pct', 'woe', 'for_iv',
    'lower_bound', 'upper_bound', 'lb_clean', 'ub_clean', 'list_values',
    'missing', 'index', 'level_0', 'branch', 'branch_str', 'mark', 'level',
    'leaf_flag', 'node_rule', 'node_branch', 'node_label', 'iv', 'rmse',
})

MAX_COLUMN_NAME_LENGTH = 128
MAX_EXAMPLES = 5

# Characters that can break out of the quoted identifiers used by the generated
# Python / SQL code, or that make no sense in a column name.
_UNSAFE_NAME_CHARS = re.compile(r'[\'"`\\;<>\x00-\x1f\x7f]')
_FORMULA_PREFIX = ('=', '+', '-', '@', '\t', '\r')
_CONTROL_CHARS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SCRIPT_PATTERN = re.compile(r'<\s*/?\s*script|javascript\s*:|<\s*iframe|on\w+\s*=\s*["\']', re.IGNORECASE)
_ID_NAME_PATTERN = re.compile(r'(^|[_\s.-])(id|uuid|guid|key|pk|identifier)$|^(id|uuid|guid)([_\s.-]|$)', re.IGNORECASE)


class CSVValidationError(ValueError):
    """Raised when an input file is rejected. ``problems`` lists every reason."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__(self.message)

    @property
    def message(self):
        lines = ["The file was rejected for the following reason(s):"]
        lines += [f"- {p}" for p in self.problems]
        return "\n".join(lines)


def _preview(value, limit=40):
    text = str(value).replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
    return text if len(text) <= limit else text[:limit] + '...'


# A function call such as SUM( / HYPERLINK( / cmd( with no space before "(".
_FUNCTION_CALL = re.compile(r'[A-Za-z_][\w.]*\(')


def _looks_like_formula(text):
    """True only for values a spreadsheet would actually run as a formula.

    Ordinary data that merely starts with - + or @ is allowed: negative amounts,
    "-16701 (Bharti Airtel)", phone numbers like "+91 98765 43210", "@handle".
    Rejected: anything starting with "=", "@" followed by a function call
    ("@SUM(A1)"), and "+"/"-" values containing a function call or DDE markers
    ("+HYPERLINK(...)", "-2+3+cmd|' /C calc'!A0").
    """
    stripped = text.lstrip(' \t\r\n')
    if len(stripped) < 2 or stripped[0] not in '=+-@':
        return False
    if stripped[0] == '=':
        return True
    body = stripped[1:]
    if _FUNCTION_CALL.search(body):
        return True
    return stripped[0] in '+-' and ('|' in body or '!' in body or '=' in body)


def read_raw_header(path):
    """Return the header row exactly as written in the file."""
    try:
        with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
            sample = handle.read(1024 * 1024)
    except UnicodeDecodeError:
        raise CSVValidationError([
            "The file is not UTF-8 encoded. Re-save it as 'CSV UTF-8' and upload it again."
        ])
    if not sample.strip():
        raise CSVValidationError(["The file is empty."])
    try:
        return next(csv.reader(io.StringIO(sample)))
    except (csv.Error, StopIteration) as exc:
        raise CSVValidationError([f"The header row could not be parsed as CSV ({exc})."])


def validate_csv_header(header):
    """Collect every problem with the column names in ``header``."""
    problems = []
    if len(header) < 2:
        problems.append(
            f"The file has {len(header)} column(s). At least two are needed "
            "(one target and one or more predictors). Check that the delimiter is a comma."
        )

    blanks = [i + 1 for i, name in enumerate(header) if not name.strip()]
    if blanks:
        problems.append(
            f"Blank column name(s) at position(s) {', '.join(map(str, blanks[:20]))}. "
            "Every column needs a name."
        )

    seen = {}
    for i, name in enumerate(header):
        if name.strip():
            seen.setdefault(name.strip(), []).append(i + 1)
    duplicates = {n: pos for n, pos in seen.items() if len(pos) > 1}
    for name, positions in list(duplicates.items())[:20]:
        problems.append(
            f"Duplicate column name '{_preview(name)}' at positions {', '.join(map(str, positions))}. "
            "Column names must be unique."
        )

    # Python export lower-cases variable names, so names differing only by case collide.
    folded = {}
    for name in seen:
        folded.setdefault(name.lower(), []).append(name)
    for names in folded.values():
        if len(names) > 1:
            problems.append(
                f"Columns {', '.join(repr(n) for n in names)} differ only by upper/lower case. "
                "They would collide in the exported code; rename one of them."
            )

    for i, name in enumerate(header):
        stripped = name.strip()
        if not stripped:
            continue
        where = f"Column {i + 1} ('{_preview(stripped)}')"
        if len(stripped) > MAX_COLUMN_NAME_LENGTH:
            problems.append(f"{where} is longer than {MAX_COLUMN_NAME_LENGTH} characters.")
        if stripped.startswith(_FORMULA_PREFIX):
            problems.append(
                f"{where} starts with '{_preview(stripped[0])}'. Names starting with = + - @ can run "
                "as spreadsheet formulas (CSV injection)."
            )
        bad = sorted(set(_UNSAFE_NAME_CHARS.findall(stripped)))
        if bad:
            shown = ', '.join(repr(c) for c in bad)
            problems.append(
                f"{where} contains unsafe character(s) {shown}. Quotes, backticks, backslashes, "
                "semicolons, angle brackets and control characters are not allowed because they "
                "can inject code into the exported Python/SQL."
            )
    return problems


def validate_cell_values(df):
    """Reject text values that look like formula / script injection payloads."""
    problems = []
    for column in df.columns:
        series = df[column]
        if not (pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)):
            continue
        text = series.dropna().astype(str)
        if text.empty:
            continue
        checks = (
            ("a spreadsheet formula (e.g. =..., @SUM(...), +HYPERLINK(...), DDE payloads)",
             text.map(_looks_like_formula)),
            ("control character(s)", text.str.contains(_CONTROL_CHARS)),
            ("HTML/script content", text.str.contains(_SCRIPT_PATTERN)),
        )
        for label, mask in checks:
            hits = text[mask]
            if hits.empty:
                continue
            examples = ', '.join(
                f"row {int(idx) + 2}: '{_preview(val)}'" for idx, val in hits.head(MAX_EXAMPLES).items()
            )
            more = f" (+{len(hits) - MAX_EXAMPLES} more)" if len(hits) > MAX_EXAMPLES else ""
            problems.append(
                f"Column '{_preview(column)}' has {len(hits)} value(s) containing {label}: {examples}{more}."
            )
    return problems


def sanitize_column_names(columns, renames=None):
    """Return ``(new_columns, applied_renames)``.

    ``renames`` (from a saved tree's ``column_renames``) is applied first so a
    re-import maps columns exactly as before; any remaining reserved name (or
    surrounding whitespace) is then fixed automatically.
    """
    renames = dict(renames or {})
    originals = set(columns)
    applied = {}
    taken = set()
    result = []
    for original in columns:
        name = renames.get(original)
        if name is None:
            name = str(original).strip()
            while name in RESERVED_COLUMNS or name in taken or (name != original and name in originals):
                name = name + '_'
        if name != original:
            applied[original] = name
        taken.add(name)
        result.append(name)
    return result, applied


# Version of the CSV reader recorded with saved trees. Trees saved before it
# existed were built with plain ``pd.read_csv`` and are re-imported that way, so
# their category values and bounds still match the data.
CSV_READER_VERSION = 2

# Cells read as missing in a numeric column (pandas' default NA spellings).
NA_TOKENS = frozenset({
    '', '#N/A', '#N/A N/A', '#NA', '-1.#IND', '-1.#QNAN', '-NaN', '-nan', '1.#IND',
    '1.#QNAN', '<NA>', 'N/A', 'NA', 'NULL', 'NaN', 'None', 'n/a', 'nan', 'null',
})
_LEADING_ZERO = re.compile(r'^[+-]?0\d')
# 1,234 / 1,234,567.5 / Indian grouping 1,99,999 ; not "12,34" or "1,2".
_GROUPED_NUMBER = re.compile(r'^[+-]?\d{1,3}(?:,\d{2})*(?:,\d{3})+(?:\.\d+)?$')
MAX_LINE_EXAMPLES = 10


def check_row_shapes(path, header):
    """Return ``(width, problems)``: the number of real columns and any ragged rows.

    pandas does not reject a data row with an extra field when it is the first
    row (it silently turns the first column into the row index and shifts every
    column left), and fills short rows with blanks. Both misalign values with
    their column names, so every row must have exactly one field per column.
    Trailing empty fields (a comma at the end of every line, typical of Excel
    exports) are allowed and dropped together with their blank header names.
    """
    width = len(header)
    while width > 0 and not header[width - 1].strip():
        width -= 1
    extra, short = [], []
    csv.field_size_limit(2 ** 31 - 1)
    with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
        reader = csv.reader(handle)
        try:
            next(reader)
            for row in reader:
                if not row or all(not field.strip() for field in row):
                    continue  # blank line
                if len(row) > width and any(field.strip() for field in row[width:]):
                    extra.append((reader.line_num, len(row)))
                elif len(row) < width:
                    short.append((reader.line_num, len(row)))
        except csv.Error as exc:
            return width, [f"The file could not be parsed as CSV near line {reader.line_num}: {exc}"]
    problems = []
    for rows, what, hint in (
        (extra, "more", "A value probably contains a comma but is not wrapped in double quotes "
                        '(write "Mumbai, MH", not Mumbai, MH).'),
        (short, "fewer", "A value may be missing its separator, or contain an unclosed double quote."),
    ):
        if rows:
            shown = ', '.join(f"line {line} ({count} fields)" for line, count in rows[:MAX_LINE_EXAMPLES])
            more = f" (+{len(rows) - MAX_LINE_EXAMPLES} more)" if len(rows) > MAX_LINE_EXAMPLES else ""
            problems.append(f"{len(rows)} row(s) have {what} values than the {width} column names: "
                            f"{shown}{more}. {hint}")
    return width, problems


def infer_column(series):
    """Type one column read as text. Returns ``(column, note or None)``.

    * Numbers (including 1e10, inf, and thousands separators such as 1,234 or
      1,99,999) become a numeric column; NA spellings (NA, null, N/A...) and
      blanks in it become missing. Infinite values become missing.
    * A number-like column with leading zeros (ZIP / branch codes such as 00123)
      stays text, so 00123, 0123 and 123 remain different values.
    * Anything else stays text, exactly as written; only blank cells are missing,
      so a real value such as "NA" (North America) is kept.
    """
    name = series.name
    blank = (series == '') | series.str.isspace() | series.isna()
    text = series.mask(blank)
    # Cheap rejection of ordinary text columns from a sample before converting everything.
    sample = text.dropna().iloc[:500].str.strip()
    missed = sample[pd.to_numeric(sample, errors='coerce').isna()]
    if not (missed.isin(NA_TOKENS) | missed.str.match(_GROUPED_NUMBER)).all():
        return text, None

    numbers = pd.to_numeric(series, errors='coerce')
    failed = series[numbers.isna()].str.strip()
    failed = failed[~failed.isin(NA_TOKENS)]  # blanks and NA spellings are missing
    note = None
    if not failed.empty:
        grouped = failed.str.match(_GROUPED_NUMBER)
        if not grouped.all():
            return text, None
        numbers = pd.to_numeric(series.str.replace(',', '', regex=False), errors='coerce')
        note = f"'{name}': thousands separators removed (e.g. '{failed.iloc[0]}' read as a number)."
    if numbers.isna().all():
        return pd.Series(np.nan, index=series.index, name=name, dtype=float), None
    leading_zero = series.str.match(_LEADING_ZERO) & numbers.notna()
    if leading_zero.any():
        example = series[leading_zero].iloc[0].strip()
        return text, (f"'{name}': kept as text because values have leading zeros "
                      f"(e.g. '{example}'), so codes stay distinct.")
    column = numbers.rename(name)
    if pd.api.types.is_float_dtype(column):
        infinite = np.isinf(column)
        if infinite.any():
            column = column.mask(infinite)
            inf_note = f"'{name}': {int(infinite.sum())} infinite value(s) treated as missing."
            note = f"{note} {inf_note}" if note else inf_note
    return column, note


def load_validated_csv(path, renames=None, notices=None, infer_types=True):
    """Validate ``path`` and return ``(df, applied_renames)`` or raise CSVValidationError.

    ``notices`` (a list) receives human-readable notes about automatic fixes.
    ``infer_types=False`` reads with plain pandas typing, for trees saved before
    CSV_READER_VERSION 2.
    """
    header = read_raw_header(path)
    width, problems = check_row_shapes(path, header)
    trailing = len(header) - width
    header = header[:width]
    problems = validate_csv_header(header) + problems
    if problems:
        raise CSVValidationError(problems)

    read_options = dict(encoding='utf-8-sig', index_col=False, usecols=list(range(width)))
    if infer_types:
        read_options.update(dtype=str, keep_default_na=False, na_values=[])
    try:
        df = pd.read_csv(path, **read_options)
    except Exception as exc:  # pandas parser errors: bad quoting...
        raise CSVValidationError([f"The file could not be parsed as CSV: {exc}"])
    if df.shape[0] == 0:
        raise CSVValidationError(["The file has a header row but no data rows."])

    if infer_types:
        columns = {}
        for column in df.columns:
            columns[column], note = infer_column(df[column])
            if note and notices is not None:
                notices.append(note)
        df = pd.DataFrame(columns, index=df.index)
    if notices is not None and trailing:
        notices.append(f"{trailing} empty trailing column(s) (a comma at the end of each line) ignored.")

    problems = validate_cell_values(df)
    if problems:
        raise CSVValidationError(problems)

    new_columns, applied = sanitize_column_names(list(df.columns), renames)
    df.columns = new_columns
    return df, applied


def suggest_drops(df, exclude=()):
    """Return ``{column: reason}`` for ID-like and zero-variance columns."""
    suggestions = {}
    rows = len(df)
    for column in df.columns:
        if column in exclude:
            continue
        series = df[column]
        non_null = series.dropna()
        unique = non_null.nunique()
        # One value plus blanks still separates "value" from "missing": keep it.
        if unique <= 1 and (non_null.empty or len(non_null) == len(series)):
            if non_null.empty:
                suggestions[column] = "Zero variance: every value is missing"
            else:
                suggestions[column] = f"Zero variance: single value '{_preview(non_null.iloc[0], 20)}'"
            continue
        if rows < 10 or len(non_null) == 0:
            continue
        if pd.api.types.is_float_dtype(series) and not (non_null % 1 == 0).all():
            continue  # continuous measurements are naturally all-unique
        ratio = unique / len(non_null)
        name_hint = bool(_ID_NAME_PATTERN.search(str(column)))
        is_text = pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)
        if name_hint and ratio >= 0.9:
            suggestions[column] = f"Looks like an ID / key: the name suggests an identifier and {ratio:.0%} of values are unique"
        elif is_text and ratio >= 0.95:
            suggestions[column] = f"Looks like an ID / primary key: {ratio:.0%} of text values are unique"
        elif not is_text and ratio == 1.0 and len(non_null) == rows:
            # An all-unique integer is an ID when it is (nearly) a running sequence;
            # amounts such as income can be all-unique without being identifiers.
            span = float(non_null.max()) - float(non_null.min()) + 1
            if span <= 1.1 * rows:
                suggestions[column] = "Looks like an ID / row number: every value is unique and sequential"
    return suggestions


def assert_public_url(url):
    """Raise ValueError unless ``url`` is http(s) and resolves only to public IPs.

    Set ``ALLOW_PRIVATE_URLS=true`` to allow internal hosts deliberately.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError("Only http:// and https:// URLs are supported.")
    if os.getenv('ALLOW_PRIVATE_URLS', 'false').lower() == 'true':
        return
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve host '{parsed.hostname}': {exc}")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError(
                f"URL host '{parsed.hostname}' resolves to a private or internal address ({address}). "
                "Only public URLs can be imported."
            )


def fetch_public_url(url, max_redirects=3, timeout=60):
    """GET ``url`` following redirects only to public hosts; return the response."""
    import requests

    for _ in range(max_redirects + 1):
        assert_public_url(url)
        response = requests.get(url, timeout=timeout, allow_redirects=False)
        if response.is_redirect or response.is_permanent_redirect:
            url = requests.compat.urljoin(url, response.headers.get('Location', ''))
            continue
        response.raise_for_status()
        return response
    raise ValueError("Too many redirects while downloading the file.")
