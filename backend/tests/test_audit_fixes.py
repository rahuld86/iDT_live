"""Regression tests for the issues found in the December 2026 audit."""

import io

import fakeredis
import numpy as np
import pandas as pd
import pytest

import app as app_module
import util
from flask_jwt_extended import create_access_token
from session.cache import DataFrameCache
from session.cleanup import SessionCleanup
from session.dataframe_store import LocalDiskDataFrameStore
from session.manager import SessionBusy, SessionManager
from session.store_redis import SessionStore


@pytest.fixture
def app_client(tmp_path):
    store = SessionStore(client=fakeredis.FakeRedis(decode_responses=True))
    df_store = LocalDiskDataFrameStore(base_dir=str(tmp_path / "dfstore"))
    manager = SessionManager(store, df_store, DataFrameCache(max_bytes=64 * 1024 * 1024))
    original = app_module.session_manager
    app_module.session_manager = manager
    app_module.app.config["TESTING"] = True
    with app_module.app.app_context():
        token = create_access_token(identity="audit")
    try:
        yield app_module.app.test_client(), manager, {"Authorization": f"Bearer {token}"}
    finally:
        app_module.session_manager = original


def _upload(client, headers, text):
    return client.post("/api/upload", data={"file": (io.BytesIO(text.encode()), "d.csv")},
                       content_type="multipart/form-data", headers=headers)


def _rows(n=400, seed=1):
    rng = np.random.default_rng(seed)
    x = rng.normal(50, 10, n).round(1)
    city = rng.choice(["Pune", "Delhi", "Goa"], n)
    y = (rng.random(n) < np.where(x > 52, 0.6, 0.15)).astype(int)
    return pd.DataFrame({"x": x, "city": city, "target": y})


def _tree(client, headers, df=None, depth=1):
    df = _rows() if df is None else df
    assert _upload(client, headers, df.to_csv(index=False)).status_code == 200
    assert client.post("/api/setTarget", json={"target": "target"}, headers=headers).status_code == 200
    assert client.post("/api/defineHP", json={"max_depth": depth, "min_node_split": 40, "min_leaf_size": 20,
                                              "max_branches": 3}, headers=headers).status_code == 200
    assert client.post("/api/keepVar", json={"x": "numerical", "city": "categorical"},
                       headers=headers).status_code == 200
    resp = client.post("/api/autoTree", headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return pd.DataFrame(resp.get_json()["node_master"])


# --------------------------------------------------------------------------- #
# Algorithm
# --------------------------------------------------------------------------- #
def test_scientific_notation_bin_bounds_are_parsed():
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"v": rng.normal(0, 1e-5, 2000)})
    df["badflag"] = (df["v"] > 0).astype(int)
    mapper = pd.DataFrame({"column_name": ["v"], "datatype": ["numerical"]})
    _, bins, track, _, _ = util.fine_bins(df[["v"]], df["badflag"], "v", mapper)
    real = bins[bins["bins"].astype(str) != "Missing"]
    assert real["lb_clean"].notna().all() and real["ub_clean"].notna().all()
    assert (real["ub_clean"] > real["lb_clean"]).all()
    assert real["ub_clean"].abs().max() < 1e-3  # e-05 kept, not stripped to "-1.08-05"


def test_split_falls_back_to_next_variable():
    rng = np.random.default_rng(2)
    n = 1000
    df = pd.DataFrame({"c": rng.choice(list("ab"), n), "x": rng.normal(0, 1, n)})
    df["badflag"] = (rng.random(n) < np.where(df.x > 0, 0.5, 0.1)).astype(int)
    # Category 'b' is tiny so 'c' can never meet min_leaf_size.
    df.loc[:, "c"] = "a"
    df.loc[:5, "c"] = "b"
    df.loc[:5, "badflag"] = 1
    mapper = pd.DataFrame({"column_name": ["c", "x"], "datatype": ["categorical", "numerical"]})
    _, nm, nd = util.init_setup(df, "badflag", 2, 50, 100, 3)
    nm, _ = util.split_node(1, 100, 3, 2, 50, ["c", "x"], nm, nd, "badflag", mapper, 0, 0, [])
    assert set(nm[nm.parent_node == 1]["variable"]) == {"x"}


def test_rare_categories_share_one_key():
    n = 2000
    names = [f"m{i}" for i in range(200)]
    df = pd.DataFrame({"m": [names[i % 200] for i in range(n)]})
    y = pd.Series(np.arange(n) % 2)
    _, mapping = util.var_key_cat(df, y, "m")
    assert mapping["var_key"].nunique() == 1  # every merchant has 10 rows -> pooled


def test_check_split_masks_rejects_overlap_and_gaps():
    df, mapper = _frame()
    _, nm, nd = util.init_setup(df, "badflag", 3, 50, 20, 4)
    overlap = pd.DataFrame({"variable": "c", "lower_bound": [0, 1], "upper_bound": [1, 2], "missing": [1, 0],
                            "list_values": [["a", "b", "c"], ["c", "d", "e"]]})
    with pytest.raises(util.SplitValidationError, match="more than one branch"):
        util.add_nodes(overlap, 1, 3, 50, 0, nm, nd, "badflag", mapper, validate=True)
    gap = pd.DataFrame({"variable": "c", "lower_bound": [0, 1], "upper_bound": [1, 2], "missing": [1, 0],
                        "list_values": [["a"], ["b"]]})
    with pytest.raises(util.SplitValidationError, match="fall in no branch"):
        util.add_nodes(gap, 1, 3, 50, 0, nm, nd, "badflag", mapper, validate=True)


def _frame(n=600, seed=0):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({"x": rng.normal(50, 10, n).round(2), "c": rng.choice(list("abcde"), n)})
    df.loc[:20, "c"] = np.nan
    df["badflag"] = (rng.random(n) < 0.3).astype(int)
    return df, pd.DataFrame({"column_name": ["x", "c"], "datatype": ["numerical", "categorical"]})


def test_create_node_datasets_does_not_depend_on_row_order():
    df, mapper = _frame()
    _, nm, nd = util.init_setup(df, "badflag", 3, 50, 20, 4)
    rows = pd.DataFrame({"variable": "x", "lower_bound": [0, 50], "upper_bound": [50, 200], "missing": [1, 0],
                         "list_values": [None, None]})
    nm, nd = util.add_nodes(rows, 1, 3, 50, 0, nm, nd, "badflag", mapper)
    child = int(nm[nm.parent_node == 1]["node_number"].iloc[0])
    rows2 = pd.DataFrame({"variable": "c", "lower_bound": [0, 1], "upper_bound": [1, 2], "missing": [1, 0],
                          "list_values": [["a", "b"], ["c", "d", "e"]]})
    nm, _ = util.add_nodes(rows2, child, 3, 50, 0, nm, nd, "badflag", mapper)
    _, a = util.create_node_datasets(df, mapper, nm)
    _, b = util.create_node_datasets(df, mapper, nm.iloc[::-1].reset_index(drop=True))
    assert a.groupby("node_number").size().to_dict() == b.groupby("node_number").size().to_dict()


# --------------------------------------------------------------------------- #
# Tree editing endpoints
# --------------------------------------------------------------------------- #
def test_find_split_on_split_node_needs_replace(app_client):
    client, _, headers = app_client
    nm = _tree(client, headers, depth=2)
    assert (nm.parent_node == 1).any()
    resp = client.post("/api/findSplit", json={"node_number": 1}, headers=headers)
    assert resp.status_code == 409
    resp = client.post("/api/findSplit", json={"node_number": 1, "replace": True}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    nm = pd.DataFrame(resp.get_json()["node_master"])
    kids = nm[nm.parent_node == 1]
    assert int(kids["count"].sum()) == 400 and kids["branch"].is_unique


def test_find_split_respects_max_depth(app_client):
    client, _, headers = app_client
    nm = _tree(client, headers, depth=1)
    leaf = int(nm[nm.parent_node == 1]["node_number"].iloc[0])
    resp = client.post("/api/findSplit", json={"node_number": leaf}, headers=headers)
    assert resp.status_code == 400 and "maximum depth" in resp.get_json()["error"]


def test_add_node_rejected_split_keeps_old_subtree(app_client):
    client, _, headers = app_client
    before = _tree(client, headers, depth=2)
    bad = [{"lower_bound": 0, "upper_bound": 1, "list_values": ["Pune"], "missing": 0},
           {"lower_bound": 1, "upper_bound": 2, "list_values": ["Delhi"], "missing": 0}]
    resp = client.post("/api/addNode", json={"node_number": 1, "variable_name": "city", "splits": bad,
                                             "replace": True}, headers=headers)
    assert resp.status_code == 400 and "no branch" in resp.get_json()["error"]
    after = pd.DataFrame(client.get("/api/getTreeData", headers=headers).get_json()["node_master"])
    assert len(after) == len(before)


def test_paste_onto_ancestor_keeps_the_copied_subtree(app_client):
    client, _, headers = app_client
    df = _rows(800)
    assert _upload(client, headers, df.to_csv(index=False)).status_code == 200
    client.post("/api/setTarget", json={"target": "target"}, headers=headers)
    client.post("/api/defineHP", json={"max_depth": 3, "min_node_split": 40, "min_leaf_size": 20,
                                       "max_branches": 3}, headers=headers)
    client.post("/api/keepVar", json={"x": "numerical", "city": "categorical"}, headers=headers)
    client.post("/api/initTree", headers=headers)
    two = [{"lower_bound": 0, "upper_bound": 1, "list_values": ["Pune"], "missing": 1},
           {"lower_bound": 1, "upper_bound": 2, "list_values": ["Delhi", "Goa"], "missing": 0}]
    nm = client.post("/api/addNode", json={"node_number": 1, "variable_name": "city", "splits": two},
                     headers=headers).get_json()["node_master"]
    child = [r["node_number"] for r in nm if r["parent_node"] == 1][0]
    xs = [{"lower_bound": -1000, "upper_bound": 50, "missing": 1}, {"lower_bound": 50, "upper_bound": 1000, "missing": 0}]
    assert client.post("/api/addNode", json={"node_number": child, "variable_name": "x", "splits": xs},
                       headers=headers).status_code == 200
    resp = client.post("/api/copyNode", json={"from_node": child, "to_node": 1}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    nm = pd.DataFrame(resp.get_json()["node_master"])
    assert set(nm[nm.parent_node == 1]["variable"]) == {"x"}
    assert int(nm[nm.parent_node == 1]["count"].sum()) == 800
    # Pasting into its own descendant is refused.
    kid = int(nm[nm.parent_node == 1]["node_number"].iloc[0])
    assert client.post("/api/copyNode", json={"from_node": 1, "to_node": kid}, headers=headers).status_code == 400


def test_label_unknown_node_and_long_label(app_client):
    client, _, headers = app_client
    _tree(client, headers)
    assert client.post("/api/labelNode", json={"node_number": 999, "label": "x"}, headers=headers).status_code == 400
    assert client.post("/api/labelNode", json={"node_number": 1, "label": "x" * 101}, headers=headers).status_code == 400


# --------------------------------------------------------------------------- #
# Target handling
# --------------------------------------------------------------------------- #
def test_classification_target_must_have_two_values(app_client):
    client, _, headers = app_client
    df = _rows()
    df["target"] = df["target"] + np.arange(len(df)) % 3
    _upload(client, headers, df.to_csv(index=False))
    resp = client.post("/api/setTarget", json={"target": "target", "regression_flag": 0}, headers=headers)
    assert resp.status_code == 400 and "exactly 2 distinct values" in resp.get_json()["error"]


def test_one_two_coded_target_and_chosen_event(app_client):
    client, _, headers = app_client
    df = _rows()
    df["target"] = df["target"] + 1  # 1/2 coded
    _upload(client, headers, df.to_csv(index=False))
    info = client.post("/api/targetInfo", json={"target": "target"}, headers=headers).get_json()
    assert info["suggested_type"] == 0 and info["distinct_count"] == 2
    resp = client.post("/api/setTarget", json={"target": "target", "event_value": "2"}, headers=headers)
    assert resp.status_code == 200
    assert resp.get_json()["event_rate"] == pytest.approx(float((df["target"] == 2).mean()))


def test_text_target_is_classification_and_missing_targets_dropped(app_client):
    client, _, headers = app_client
    df = _rows()
    df["target"] = np.where(df["target"] == 1, "Yes", "No").astype(object)
    df.loc[:9, "target"] = None
    _upload(client, headers, df.to_csv(index=False))
    info = client.post("/api/targetInfo", json={"target": "target"}, headers=headers).get_json()
    assert info["suggested_type"] == 0 and info["suggested_event"] == "Yes" and info["missing_count"] == 10
    assert client.post("/api/setTarget", json={"target": "target", "regression_flag": 1},
                       headers=headers).status_code == 400
    assert client.post("/api/setTarget", json={"target": "target", "event_value": "Yes"},
                       headers=headers).status_code == 200
    client.post("/api/defineHP", json={"max_depth": 1, "min_node_split": 40, "min_leaf_size": 20}, headers=headers)
    resp = client.post("/api/keepVar", json={"x": "numerical", "city": "categorical"}, headers=headers)
    assert "10 row(s)" in resp.get_json()["warnings"][0]
    nm = client.post("/api/initTree", headers=headers).get_json()["node_master"]
    assert nm[0]["count"] == 390


# --------------------------------------------------------------------------- #
# Security / sessions
# --------------------------------------------------------------------------- #
def test_s3_paths_outside_allowed_prefix_are_refused(app_client, monkeypatch):
    client, _, headers = app_client
    monkeypatch.delenv("S3_ALLOWED_PREFIXES", raising=False)
    resp = client.post("/api/upload", json={"file": "s3://other/x.csv"}, headers=headers)
    assert resp.status_code == 403
    monkeypatch.setenv("S3_ALLOWED_PREFIXES", "s3://mine/idt/")
    with pytest.raises(PermissionError):
        app_module.check_s3_allowed("s3://mine/other/x.csv")
    with pytest.raises(PermissionError):
        app_module.check_s3_allowed("s3://mine/idt/../secret.csv")
    app_module.check_s3_allowed("s3://mine/idt/data.csv")


def test_local_paths_refused_unless_enabled(app_client, monkeypatch):
    client, _, headers = app_client
    monkeypatch.setattr(app_module, "ALLOW_LOCAL_PATHS", False)
    resp = client.post("/api/upload", json={"file": "test_data.csv"}, headers=headers)
    assert resp.status_code == 403


def test_bare_key_error_is_not_reported_as_expired_session(app_client, monkeypatch):
    client, manager, headers = app_client
    _upload(client, headers, _rows().to_csv(index=False))
    monkeypatch.setattr(app_module, "describe_target", lambda s: {}["boom"])
    resp = client.post("/api/targetInfo", json={"target": "target"}, headers=headers)
    assert resp.status_code == 500 and "expired" not in resp.get_json()["error"]


def test_workspace_lock_serializes_requests(tmp_path):
    store = SessionStore(client=fakeredis.FakeRedis(decode_responses=True))
    manager = SessionManager(store, LocalDiskDataFrameStore(base_dir=str(tmp_path)), DataFrameCache(max_bytes=1 << 20))
    with manager.lock("u1"):
        with pytest.raises(SessionBusy):
            with manager.lock("u1", wait_seconds=0.2):
                pass
        with manager.lock("u2", wait_seconds=0.2):
            pass
    with manager.lock("u1", wait_seconds=0.2):
        pass


def test_login_is_throttled(app_client, monkeypatch):
    client, _, _ = app_client
    monkeypatch.setattr(app_module, "LOGIN_MAX_FAILURES", 3)
    for _ in range(3):
        assert client.post("/api/login", json={"username": "nobody", "password": "x"}).status_code == 401
    assert client.post("/api/login", json={"username": "nobody", "password": "x"}).status_code == 429


def test_cleanup_spares_fresh_files(tmp_path):
    store = SessionStore(client=fakeredis.FakeRedis(decode_responses=True))
    df_store = LocalDiskDataFrameStore(base_dir=str(tmp_path))
    key = df_store.save_dataframe("new", "df", pd.DataFrame({"a": [1]}))
    SessionCleanup(store, df_store).sweep()           # fresh orphan: kept (grace period)
    assert df_store.list_keys("new") == [key]
    SessionCleanup(store, df_store, grace_seconds=0).sweep()
    assert df_store.list_keys("new") == []


def test_restore_tree_undo(app_client):
    client, _, headers = app_client
    nm = _tree(client, headers, depth=2)
    rows = nm.to_dict("records")
    assert client.post("/api/delSubTree", json={"node_number": 1}, headers=headers).status_code == 200
    resp = client.post("/api/restoreTree", json={"node_master": rows}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert len(resp.get_json()["node_master"]) == len(rows)
    tampered = [dict(r) for r in rows]
    tampered[-1]["count"] = 1
    assert client.post("/api/restoreTree", json={"node_master": tampered}, headers=headers).status_code == 400
