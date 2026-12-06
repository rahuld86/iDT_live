"""Input-file checks, reserved-column renames, drop suggestions, hyperparameter
validation and the split logic (separate missing node, contiguous bins)."""

import io
import json

import fakeredis
import numpy as np
import pandas as pd
import pytest

import app as app_module
import util
from data_checks import (
    CSVValidationError, sanitize_column_names, suggest_drops, validate_csv_header,
    validate_cell_values,
)
from flask_jwt_extended import create_access_token
from session.cache import DataFrameCache
from session.dataframe_store import LocalDiskDataFrameStore
from session.manager import SessionManager
from session.store_redis import SessionStore


@pytest.fixture
def app_client(tmp_path):
    store = SessionStore(client=fakeredis.FakeRedis(decode_responses=True))
    df_store = LocalDiskDataFrameStore(base_dir=str(tmp_path / "dfstore"))
    manager = SessionManager(store, df_store, DataFrameCache(max_bytes=64 * 1024 * 1024))
    original = app_module.session_manager
    app_module.session_manager = manager
    flask_app = app_module.app
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        token = create_access_token(identity="checks")
    try:
        yield flask_app.test_client(), manager, {"Authorization": f"Bearer {token}"}, tmp_path
    finally:
        app_module.session_manager = original


def _upload(client, headers, text, name="data.csv"):
    return client.post("/api/upload", data={"file": (io.BytesIO(text.encode("utf-8")), name)},
                       content_type="multipart/form-data", headers=headers)


def _csv(header, rows):
    return "\n".join([header] + rows) + "\n"


GOOD_ROWS = [f"{i},{20 + i % 7},{1000 + i * 3},{'Yes' if i % 3 == 0 else 'No'}" for i in range(60)]


# --------------------------------------------------------------------------- #
# Header / value validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("header, fragment", [
    (["a", "", "b"], "Blank column name"),
    (["a", "b", "a"], "Duplicate column name 'a'"),
    (["Age", "age"], "differ only by upper/lower case"),
    (["a", "=cmd"], "spreadsheet formulas"),
    (["a", "b'; DROP TABLE x"], "unsafe character"),
    (["only"], "At least two are needed"),
])
def test_header_problems_are_reported(header, fragment):
    problems = validate_csv_header(header)
    assert any(fragment in p for p in problems), problems


def test_formula_and_script_values_are_rejected_but_numbers_pass():
    df = pd.DataFrame({"city": ["Pune", "=HYPERLINK(\"x\")", "-5", "@SUM(A1)", "<script>x</script>"]})
    problems = validate_cell_values(df)
    text = " ".join(problems)
    assert "spreadsheet formula" in text and "row 3" in text and "row 5" in text
    assert "HTML/script" in text
    assert "row 4" not in text.split("HTML")[0]  # "-5" is a plain number


def test_upload_rejection_lists_every_reason(app_client):
    client, _m, headers, _tmp = app_client
    resp = _upload(client, headers, _csv("id,,id,target", ["1,2,3,Yes", "2,3,4,No"]))
    assert resp.status_code == 400
    body = resp.get_json()
    assert len(body["problems"]) >= 2
    assert "Blank column name" in body["error"] and "Duplicate column name" in body["error"]


def test_upload_rejects_formula_cells(app_client):
    client, _m, headers, _tmp = app_client
    rows = [f"{i},{'=1+1' if i == 3 else 'x'},Yes" for i in range(20)]
    resp = _upload(client, headers, _csv("n,label,target", rows))
    assert resp.status_code == 400
    assert "row 5" in resp.get_json()["error"]


def test_upload_filename_cannot_escape_uploads_dir():
    path = app_module._new_upload_path("../../etc/passwd.csv")
    assert ".." not in path.replace("\\", "/").split("/uploads/")[1]


# --------------------------------------------------------------------------- #
# Reserved column renames survive save -> import
# --------------------------------------------------------------------------- #
def test_sanitize_renames_reserved_and_avoids_collisions():
    names, renames = sanitize_column_names(["count", "count_", " sum ", "age"])
    assert names == ["count__", "count_", "sum_", "age"]
    assert renames == {"count": "count__", " sum ": "sum_"}
    # Saved renames are applied verbatim on re-import.
    names, renames = sanitize_column_names(["count", "age"], {"count": "count_"})
    assert names == ["count_", "age"] and renames == {"count": "count_"}


def test_reserved_columns_renamed_exported_and_reimported(app_client):
    client, manager, headers, tmp = app_client
    csv_text = _csv("id,count,node_number,target", GOOD_ROWS)
    csv_path = tmp / "reserved.csv"
    csv_path.write_text(csv_text)

    resp = client.post("/api/upload", json={"file": str(csv_path)}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["column_renames"] == {"count": "count_", "node_number": "node_number_"}
    assert body["columnsList"] == ["id", "count_", "node_number_", "target"]

    assert client.post("/api/setTarget", json={"target": "target", "regression_flag": 0}, headers=headers).status_code == 200
    assert client.post("/api/defineHP", json={"max_depth": 2, "min_node_split": 10, "min_leaf_size": 5,
                                              "max_branches": 3}, headers=headers).status_code == 200
    resp = client.post("/api/keepVar", json={"id": "drop", "count_": "numerical", "node_number_": "numerical"}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert client.post("/api/autoTree", headers=headers).status_code == 200

    saved = client.get("/api/downloadTree", headers=headers).get_json()
    assert saved["column_renames"] == {"count": "count_", "node_number": "node_number_"}
    assert saved["regression_flag"] == 0

    tree_path = tmp / "tree.json"
    tree_path.write_text(json.dumps(saved))
    resp = client.post("/api/importTree", json={"file_name": str(tree_path)}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    state = manager.resolve("user:checks")
    assert state.column_renames == {"count": "count_", "node_number": "node_number_"}
    assert "count_" in manager.active_df_for_tree(state).columns


# --------------------------------------------------------------------------- #
# Drop suggestions
# --------------------------------------------------------------------------- #
def test_drop_suggestions_flag_ids_and_constants():
    df = pd.DataFrame({
        "customer_id": [f"C{i:04d}" for i in range(50)],
        "row": range(50),
        "constant": [7] * 50,
        "empty": [np.nan] * 50,
        "age": [20 + i % 9 for i in range(50)],
        "score": np.linspace(0, 1, 50),  # continuous: unique but not an ID
        "target": [i % 2 for i in range(50)],
    })
    reasons = suggest_drops(df, exclude=("target",))
    assert set(reasons) == {"customer_id", "row", "constant", "empty"}
    assert "Zero variance" in reasons["constant"] and "ID" in reasons["row"]


def test_drop_suggestions_endpoint(app_client):
    client, _m, headers, _tmp = app_client
    assert _upload(client, headers, _csv("id,age,amount,target", GOOD_ROWS)).status_code == 200
    client.post("/api/setTarget", json={"target": "target", "regression_flag": 0}, headers=headers)
    resp = client.get("/api/getDropSuggestions", headers=headers)
    assert resp.status_code == 200
    assert set(resp.get_json()["suggestions"]) == {"id"}  # amount is all-unique but not sequential


# --------------------------------------------------------------------------- #
# Hyperparameter validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("payload, fragment", [
    ({"max_branches": 12}, "max_branches must be between 2 and 9"),
    ({"max_depth": 0}, "max_depth must be between 1"),
    ({"min_leaf_size": "abc"}, "min_leaf_size must be a whole number"),
    ({"criteria": "chi2"}, "criteria must be"),
    ({"unique_var": 3}, "unique_var must be between 0 and 1"),
])
def test_define_hp_rejects_invalid_values(app_client, payload, fragment):
    client, _m, headers, _tmp = app_client
    resp = client.post("/api/defineHP", json=payload, headers=headers)
    assert resp.status_code == 400
    assert fragment in resp.get_json()["error"]


def test_define_hp_warns_when_leaves_cannot_fit(app_client):
    client, _m, headers, _tmp = app_client
    resp = client.post("/api/defineHP", json={"min_node_split": 100, "min_leaf_size": 80}, headers=headers)
    assert resp.status_code == 200
    assert "warnings" in resp.get_json()


# --------------------------------------------------------------------------- #
# Split logic
# --------------------------------------------------------------------------- #
def _frame(n=600, seed=0):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "x": rng.normal(50, 10, n).round(2),
        "z": rng.choice([0.5, 0.7, 0.9, 1.1], n),
        "c": rng.choice(list("abcde"), n),
    })
    df.loc[:40, "x"] = np.nan
    df.loc[:20, "c"] = np.nan
    df["badflag"] = (rng.random(n) < 0.2 + 0.3 * (df["x"].fillna(50) > 55)).astype(int)
    mapper = pd.DataFrame({"column_name": ["x", "z", "c"], "datatype": ["numerical", "numerical", "categorical"]})
    return df, mapper


def _children_total(node_master, parent=1):
    return int(node_master[node_master.parent_node == parent]["count"].sum())


def test_separate_missing_node_numeric_and_categorical():
    df, mapper = _frame()
    x_col, node_master, node_datasets = util.init_setup(df, "badflag", 3, 50, 20, 4)
    numeric = pd.DataFrame({"variable": "x", "lower_bound": [0, 45, None], "upper_bound": [45, 100, None],
                            "missing": [0, 0, 1], "list_values": [None, None, None]})
    nm, nd = util.add_nodes(numeric, 1, 3, 50, 0, node_master, node_datasets, "badflag", mapper)
    kids = nm[nm.parent_node == 1].reset_index(drop=True)
    assert kids["count"].tolist() == [int((df.x <= 45).sum()), int((df.x > 45).sum()), int(df.x.isna().sum())]
    assert kids.loc[2, "node_rule"] == "x == np.nan" and kids.loc[2, "missing"] == 1
    assert _children_total(nm) == len(df)

    categorical = pd.DataFrame({"variable": "c", "lower_bound": [0, 1, None], "upper_bound": [1, 2, None],
                                "missing": [0, 0, 1], "list_values": [["a", "b"], ["c", "d", "e"], []]})
    nm, _ = util.add_nodes(categorical, 1, 3, 50, 0, node_master, node_datasets, "badflag", mapper)
    assert _children_total(nm) == len(df)


def test_missing_node_skipped_when_node_has_no_missing_values():
    df, mapper = _frame()
    x_col, node_master, node_datasets = util.init_setup(df, "badflag", 3, 50, 20, 4)
    rows = pd.DataFrame({"variable": "z", "lower_bound": [0, 0.7, None], "upper_bound": [0.7, 2, None],
                         "missing": [0, 0, 1], "list_values": [None] * 3})
    nm, _ = util.add_nodes(rows, 1, 3, 50, 0, node_master, node_datasets, "badflag", mapper)
    assert len(nm[nm.parent_node == 1]) == 2


def test_eval_split_matches_add_nodes_and_rederivation():
    df, mapper = _frame()
    x_col, node_master, node_datasets = util.init_setup(df, "badflag", 3, 50, 20, 4)
    rows = pd.DataFrame({"variable": "x", "lower_bound": [0, 40, 55, None], "upper_bound": [40, 55, 100, None],
                         "missing": [0, 1, 0, 0], "list_values": [None] * 4})
    rows = rows.iloc[:3]
    evaluated = util.eval_split(1, node_datasets, "badflag", rows, mapper)
    nm, _ = util.add_nodes(rows, 1, 3, 50, 0, node_master, node_datasets, "badflag", mapper)
    assert evaluated["all_records"].tolist() == nm[nm.parent_node == 1]["count"].tolist()
    _, rederived = util.create_node_datasets(df, mapper, nm)
    counts = rederived[rederived.node_number != 1].groupby("node_number").size().tolist()
    assert counts == nm[nm.parent_node == 1]["count"].tolist()


def test_discrete_decimal_bins_do_not_overlap():
    df, mapper = _frame()
    x_col, node_master, node_datasets = util.init_setup(df, "badflag", 3, 50, 20, 4)
    best = util.best_split(1, node_datasets, x_col, "badflag", "z", 20, 4, mapper)
    nm, _ = util.add_nodes(best, 1, 3, 50, 0, node_master, node_datasets, "badflag", mapper)
    assert _children_total(nm) == len(df)


def test_best_split_fallback_is_json_safe_and_keeps_decimals():
    df, mapper = _frame()
    x_col, _nm, node_datasets = util.init_setup(df, "badflag", 3, 50, 20, 4)
    fallback = util.best_split(1, node_datasets, x_col, "badflag", "x", 10_000, 4, mapper)
    json.dumps(app_module.df_to_json_safe(fallback))  # no Interval objects
    assert fallback["list_values"].iloc[0].startswith("(") and "." in fallback["list_values"].iloc[0]
    assert pd.isna(fallback["lower_bound"].iloc[-1]) and fallback["missing"].iloc[-1] == 1


def test_gini_and_unique_var_and_branch_limit():
    df, mapper = _frame()
    nm, _ = util.build_tree(df, "badflag", 3, 50, 20, 4, mapper, 0, 0, 1, "gini")
    for node in nm[nm.leaf_flag == 1].node_number:
        used = [v for v in util.track_parents(nm, node) if v != "Parent"]
        assert len(used) == len(set(used)), used
    x_col, node_master, node_datasets = util.init_setup(df, "badflag", 3, 50, 20, 4)
    too_many = pd.DataFrame({"variable": "x", "lower_bound": range(10), "upper_bound": range(1, 11),
                             "missing": 0, "list_values": None})
    with pytest.raises(ValueError, match="at most 9 branches"):
        util.add_nodes(too_many, 1, 3, 50, 0, node_master, node_datasets, "badflag", mapper)


def test_branch_strings_distinguish_deep_levels():
    assert util.branch_str(1.111111) != util.branch_str(1.11111)


def test_new_upload_is_not_served_stale_by_another_worker(tmp_path):
    """Two gunicorn workers share Redis and disk but have separate caches."""
    redis = fakeredis.FakeRedis(decode_responses=True)
    df_store = LocalDiskDataFrameStore(base_dir=str(tmp_path / "dfstore"))
    worker_a = SessionManager(SessionStore(client=redis), df_store, DataFrameCache(max_bytes=1 << 26))
    worker_b = SessionManager(SessionStore(client=redis), df_store, DataFrameCache(max_bytes=1 << 26))
    sid = "user:stale"

    state = worker_a.resolve(sid)
    state.df_key = worker_a.set_dataframe(sid, state, "df", pd.DataFrame({"Outcome": [0, 1]}))
    worker_a.persist(sid, state)
    assert list(worker_b.active_df(worker_b.resolve(sid)).columns) == ["Outcome"]  # B caches it

    state = worker_a.resolve(sid)
    state.df_key = worker_a.set_dataframe(sid, state, "df", pd.DataFrame({"Outcome1": [1, 0]}))
    worker_a.persist(sid, state)
    assert list(worker_b.active_df(worker_b.resolve(sid)).columns) == ["Outcome1"]
