import pandas as pd
import numpy as np
import math
import re
import logging
import warnings

logger = logging.getLogger(__name__)
# pandas emits FutureWarnings for concat/groupby patterns used throughout; keep
# other warnings (they may point at real problems) visible.
warnings.filterwarnings('ignore', category=FutureWarning)
warnings.filterwarnings('ignore', message='.*SettingWithCopy.*')

def is_na_like(value):
    """Return True if value should be treated as missing/empty.
    Handles scalars, strings, lists, numpy arrays without causing
    ambiguous truth-value errors.
    """
    # Treat empty list/array as NA-like
    if isinstance(value, (list, tuple, set)):
        return len(value) == 0
    if isinstance(value, np.ndarray):
        return value.size == 0
    # For scalars/strings, defer to pandas isna
    try:
        result = pd.isna(value)
        # If result is an array/Series, reduce deterministically
        if isinstance(result, (np.ndarray, pd.Series)):
            if result.size == 0:
                return True
            # Treat NA-like if all elements are NA-like
            return bool(np.all(result))
        return bool(result)
    except Exception:
        return False

# Branch ids encode one decimal digit per level, so a node can have at most 9
# children and branch strings need enough precision for deep trees.
MAX_BRANCHES_LIMIT = 9
MAX_DEPTH_LIMIT = 12


class NoEligibleVariable(Exception):
    """No variable is left to split on (e.g. unique_var excluded all of them)."""


class SplitValidationError(ValueError):
    """A manual split would lose or double-count records."""


def check_split_masks(node_sp, splits, variable):
    """Raise SplitValidationError unless every record lands in exactly one branch."""
    if not splits:
        raise SplitValidationError("A split needs at least two branches.")
    hits = sum(mask.astype(int) for mask, *_ in splits)
    problems = []
    uncovered = node_sp[hits == 0]
    if len(uncovered):
        values = uncovered[variable]
        examples = ', '.join(repr(v) for v in pd.unique(values.dropna())[:5])
        missing_part = f"{int(values.isna().sum())} missing value(s)" if values.isna().any() else ""
        detail = ', '.join(x for x in (examples and f"values {examples}", missing_part) if x)
        problems.append(f"{len(uncovered)} record(s) fall in no branch ({detail}). "
                        "Every value (and Missing) must be assigned to a branch.")
    overlap = int((hits > 1).sum())
    if overlap:
        problems.append(f"{overlap} record(s) fall in more than one branch. "
                        "Branches must not overlap (each value, and Missing, in one branch only).")
    if problems:
        raise SplitValidationError(' '.join(problems))


def branch_str(value):
    """String form of a branch id used for prefix (subtree) matching."""
    return format(float(value), '.15g')


def fmt_num(value):
    return format(float(value), '.10g')


def interval_label(lower, upper):
    return f"({fmt_num(lower)}, {fmt_num(upper)}]"


def as_value_list(values):
    """Normalize categorical list_values (list, array, scalar, None) to a list."""
    if values is None:
        return []
    if isinstance(values, (list, tuple, set)):
        return list(values)
    if isinstance(values, (np.ndarray, pd.Series)):
        return list(np.asarray(values).ravel().tolist())
    if isinstance(values, str):
        return [] if values in ('', 'Missing', 'Parent') else [values]
    if is_na_like(values):
        return []
    return [values]


def is_missing_only(lower, upper):
    """A split row without bounds holds only the missing values."""
    return is_na_like(lower) or is_na_like(upper)


def compute_splits(node_sp, df, mapper):
    """Return ``[(mask, node_rule, node_branch, list_values), ...]`` for each split row.

    Single source of truth for how a split definition (``df`` rows with
    variable / lower_bound / upper_bound / missing / list_values) partitions the
    parent's records. Used when adding nodes, evaluating candidate splits and
    rederiving node datasets, so all three always agree.

    Numerical rows: the first bounded row is ``<= upper``, the last is
    ``> lower`` (open-ended so unseen values still land somewhere) and the rest
    are ``(lower, upper]``. A row without bounds is the separate missing node.
    """
    rows = df.reset_index(drop=True)
    missing_only = [is_missing_only(rows['lower_bound'].iloc[i], rows['upper_bound'].iloc[i])
                    for i in range(len(rows))]
    bounded = [i for i, m in enumerate(missing_only) if not m]
    first = bounded[0] if bounded else None
    last = bounded[-1] if bounded else None

    results = []
    for i in range(len(rows)):
        variable = rows['variable'].iloc[i]
        lower = rows['lower_bound'].iloc[i]
        upper = rows['upper_bound'].iloc[i]
        missing = int(rows['missing'].iloc[i]) if not is_na_like(rows['missing'].iloc[i]) else 0
        var_type = extract_dtype(variable, mapper)
        column = node_sp[variable]

        if missing_only[i]:
            mask = column.isna()
            results.append((mask, f"{variable} == np.nan", " == np.nan",
                            'Missing' if var_type == 'numerical' else []))
            continue

        if var_type == 'numerical':
            lower, upper = float(lower), float(upper)
            if i == first:
                mask = column <= upper
                rule, branch = f"{variable} <= {upper}", f" <= {upper}"
            elif i == last:
                mask = column > lower
                rule, branch = f"{variable} > {lower}", f" > {lower}"
            else:
                mask = (column > lower) & (column <= upper)
                rule = f"{variable} > {lower} and {variable} <= {upper}"
                branch = f"({lower}, {upper}]"
            label = interval_label(lower, upper)
        else:
            label = as_value_list(rows['list_values'].iloc[i])
            mask = column.isin(label)
            rule, branch = f"{variable} in {label}", f" in {label}"

        if missing == 1:
            mask = mask | column.isna()
            rule = f"({rule}) | ({variable} == np.nan)"
            branch = f"{branch} | == np.nan"
        results.append((mask, rule, branch, label))
    return results


def init_setup(input_path, event_flag, max_depth, min_node_split, min_leaf_size, max_branches):
    dataset = input_path
    X_col = dataset.drop([event_flag], axis=1).columns
    node_master_fn = pd.DataFrame(columns=['node_number','parent_node','level','branch','leaf_flag','count','events','non_events','event_rate','variable','node_rule', 'node_branch', 'lower_bound', 'upper_bound', 'node_label','list_values', 'missing'])
    count = dataset.shape[0]
    events = dataset[event_flag].sum()
    non_events = count - events
    event_rate = events / count
    row_add = pd.DataFrame([1, 0, 0, 1, 0, count, events, non_events, event_rate, 'Parent', 'Parent', 'Parent', 'Parent', 'Parent','','Parent', 0]).transpose()
    row_add.columns = ['node_number','parent_node','level','branch','leaf_flag','count','events','non_events','event_rate','variable','node_rule', 'node_branch', 'lower_bound', 'upper_bound','node_label','list_values', 'missing']
    node_master_fn = pd.concat([node_master_fn, row_add], axis=0)
    node_datasets_fn = dataset.copy()
    node_datasets_fn['node_number']=1
    return X_col, node_master_fn, node_datasets_fn

def classify_dtype(dtype):
    # True/False columns are two categories; the numeric binning cannot hold NaN in them.
    if pd.api.types.is_bool_dtype(dtype):
        return 'categorical'
    if pd.api.types.is_numeric_dtype(dtype):
        return 'numerical'
    elif pd.api.types.is_datetime64_any_dtype(dtype):
        return 'datetime'
    else:
        return 'categorical'

def extract_dtype(variable, mapper):
    filtered_mapper = mapper[mapper['column_name'] == variable]
    if filtered_mapper.empty:
        raise ValueError(f"Variable '{variable}' not found in mapper")
    return filtered_mapper['datatype'].iloc[0]

RARE_CATEGORY_MIN_ROWS = 20
RARE_CATEGORY_MIN_SHARE = 0.01


def var_key_cat(X, y, var_name):
    """Order categories by event rate and give each an integer key.

    Categories with very few rows get unreliable event rates; ranking them
    individually lets high-cardinality variables (e.g. merchant names) look far
    more predictive than they are. Rare categories are therefore pooled: they
    share one key (and one pooled event rate), so they are always grouped together.
    """
    data = pd.DataFrame(X[var_name])
    data['badflag'] = y
    rollup = data.groupby([var_name])['badflag'].agg(events="sum", all_records="count").reset_index()
    threshold = max(RARE_CATEGORY_MIN_ROWS, RARE_CATEGORY_MIN_SHARE * max(len(data), 1))
    rare = rollup['all_records'] < threshold
    rollup['event_rate'] = rollup['events'] / rollup['all_records']
    if rare.sum() >= 2:
        pooled = rollup.loc[rare, 'events'].sum() / rollup.loc[rare, 'all_records'].sum()
        rollup.loc[rare, 'event_rate'] = pooled
    rollup = rollup.sort_values(['event_rate', var_name], kind='mergesort').reset_index(drop=True)
    rollup['var_key'] = np.arange(len(rollup))
    if rare.sum() >= 2:
        rare_sorted = rollup['all_records'] < threshold
        rollup.loc[rare_sorted, 'var_key'] = rollup.loc[rare_sorted, 'var_key'].min()
    data = data.merge(rollup[['var_key', var_name]], on=var_name, how='left')
    data = data.sort_values('var_key').reset_index(drop=True)
    return data, rollup[['var_key', var_name]]

def track_parents(node_master, node_number):
    var_list = []
    while node_number > 0:
        parent_node = node_master[node_master['node_number'] == node_number]['parent_node'].iloc[0]
        variable = node_master[node_master['node_number'] == node_number]['variable'].iloc[0]
        var_list.append(variable)
        node_number = parent_node
    return var_list

def add_bins(X, y, var_name):
    data=pd.DataFrame(X[var_name])
    data['badflag']=y
    if len(pd.unique(data[var_name])) > 20:
        df1=pd.qcut(data[var_name],q=20,duplicates='drop')
        df2=pd.DataFrame(df1)
        df2.columns=['bins']
        df2=df2.join(data[['badflag',var_name]])
        if data[var_name].isna().sum() > 0:
            df2["bins"] = df2["bins"].cat.add_categories("Missing")
            df2.loc[df2['bins'].isna(), 'bins'] = 'Missing'
            new_order = ["Missing"] + list(df2["bins"].cat.categories.drop("Missing"))
            df2["bins"] = df2["bins"].cat.reorder_categories(new_order, ordered=True)
        #df2['bins']=df2['bins'].astype('string')
        df3=df2.groupby('bins')['badflag'].agg(['count', 'sum'])
        df4=df3.reset_index()
        df4['variable']=var_name
        df4.columns=['bins','count','sum','variable']
        track = 1
    else:
        df3=data.groupby(var_name)['badflag'].agg(['count', 'sum'])
        df4=df3.reset_index()
        df4['variable']=var_name
        df4.columns=['bins','count','sum','variable']
        if data[var_name].isna().sum() > 0:
            df4['bins']=df4['bins'].astype(str)
            missing_count=data[var_name].isna().sum()
            missing_sum=data[data[var_name].isna()]['badflag'].sum()
            add_record = pd.DataFrame(['Missing', missing_count, missing_sum, var_name]).transpose()
            add_record.columns = ['bins','count','sum','variable']
            df4 = pd.concat([df4, add_record], axis=0)
            df4["bins"] = pd.Categorical(df4["bins"], categories=["Missing"] + sorted(set(df4["bins"]) - {"Missing"}), ordered=True)
            #df4["bins"] = df4["bins"].cat.reorder_categories(new_order, ordered=True)
            df4=df4.sort_values('bins').reset_index(drop=True)
        track = 2
    # The appended "Missing" row makes these object dtype; keep them numeric.
    df4['count']=pd.to_numeric(df4['count']).astype(float)
    df4['sum']=pd.to_numeric(df4['sum']).astype(float)
    df4['non_events']=df4['count']-df4['sum']
    # A pure node (no events, or no non-events) has nothing to separate: IV is 0.
    total_events=df4['sum'].sum()
    total_non_events=df4['non_events'].sum()
    df4['events_pct']=df4['sum']/total_events if total_events else 0.0
    df4['nonevent_pct']=df4['non_events']/total_non_events if total_non_events else 0.0
    df4['woe']=df4.apply(lambda x: 0 if ((x['events_pct']== 0) or (x['nonevent_pct'] == 0)) else np.log(x['nonevent_pct']/x['events_pct']), axis=1)
    df4['for_iv']=(df4['nonevent_pct']-df4['events_pct'])*df4['woe']
    iv_calc=df4['for_iv'].sum()
    return iv_calc, df4, track

def add_bins_regression(X, y, var_name):
    data=pd.DataFrame(X[var_name])
    data['badflag']=y
    if len(pd.unique(data[var_name])) > 20:
        df1=pd.qcut(data[var_name],q=20,duplicates='drop')
        df2=pd.DataFrame(df1)
        df2.columns=['bins']
        df2=df2.join(data[['badflag',var_name]])
        if data[var_name].isna().sum() > 0:
            df2["bins"] = df2["bins"].cat.add_categories("Missing")
            df2.loc[df2['bins'].isna(), 'bins'] = 'Missing'
            new_order = ["Missing"] + list(df2["bins"].cat.categories.drop("Missing"))
            df2["bins"] = df2["bins"].cat.reorder_categories(new_order, ordered=True)
        #df2['bins']=df2['bins'].astype('string')
        df3=df2.groupby('bins')['badflag'].agg(['count', 'sum'])
        df3['average'] = df3.apply(lambda x: 0 if x['count']==0 else x['sum']/x['count'], axis=1)
        df4=df3.reset_index()
        df4['variable']=var_name
        df4.columns=['bins','count','sum','average','variable']
        df5 = pd.merge(df2, df4[['bins','average']], on='bins', how='left')
        df5['se']=(df5['average']-df5['badflag'])*(df5['average']-df5['badflag'])
        rmse = np.sqrt(df5['se'].sum()/df5['se'].count())
        track = 1
    else:
        df2=data[[var_name,'badflag']]
        df2[var_name]=df2[var_name].fillna('Missing')
        df3=df2.groupby(var_name)['badflag'].agg(['count', 'sum'])
        df3['average'] = df3.apply(lambda x: 0 if x['count']==0 else x['sum']/x['count'], axis=1)
        df4=df3.reset_index()
        df4['variable']=var_name
        df4.columns=['bins','count','sum','average','variable']
        df5 = pd.merge(df2, df4[['bins','average']], left_on = var_name, right_on='bins', how='left')
        df5['se']=(df5['average']-df5['badflag'])*(df5['average']-df5['badflag'])
        rmse = np.sqrt(df5['se'].sum()/df5['se'].count())
        track = 2
    return rmse, df4, track,  df5[[var_name, 'badflag', 'bins']]

def _bin_bounds(bins, track):
    """Numeric (lower, upper) for fine bins; NaN for the Missing bin.

    Quantile bins are pandas Intervals, read directly (parsing their text broke
    on scientific notation such as -1.08e-05). Discrete bins use (value - 1, value].
    """
    if track == 1:
        lower = bins.map(lambda b: float(b.left) if isinstance(b, pd.Interval) else np.nan)
        upper = bins.map(lambda b: float(b.right) if isinstance(b, pd.Interval) else np.nan)
        return pd.to_numeric(lower, errors='coerce'), pd.to_numeric(upper, errors='coerce')
    values = pd.to_numeric(pd.Series(bins, index=bins.index).astype(object).where(bins.astype(str) != 'Missing'), errors='coerce')
    return values - 1, values


def fine_bins(X, y, variable, mapper, regression=False):
    """Fine bins of ``variable`` for one node: ``(score, df_bins, track, var_type, raw_data)``.

    ``score`` is IV (classification) or RMSE (regression). ``df_bins`` has
    numeric ``lb_clean``/``ub_clean`` and, for categorical variables, the
    category values of each bin in ``list_values``.
    """
    var_type = extract_dtype(variable, mapper)
    raw_data = None
    if var_type == 'numerical':
        if regression:
            score, df_bins, track, raw_data = add_bins_regression(X, y, variable)
        else:
            score, df_bins, track = add_bins(X, y, variable)
        df_bins['list_values'] = df_bins['bins']
        mapping = None
    elif var_type == 'categorical':
        df_mod, mapping = var_key_cat(X, y, variable)
        mapping['var_key'] = pd.to_numeric(mapping['var_key'])
        if regression:
            score, df_bins, track, raw_data = add_bins_regression(df_mod, df_mod.badflag, 'var_key')
        else:
            score, df_bins, track = add_bins(df_mod, df_mod.badflag, 'var_key')
        df_bins['variable'] = variable
    else:
        raise ValueError(f"Variable '{variable}' has unsupported type '{var_type}'")
    lower, upper = _bin_bounds(df_bins['bins'], track)
    df_bins['lower_bound'] = lower.values
    df_bins['upper_bound'] = upper.values
    df_bins['lb_clean'] = lower.values
    df_bins['ub_clean'] = upper.values
    if mapping is not None:
        def values_in(row):
            if pd.isna(row['lb_clean']) or pd.isna(row['ub_clean']):
                return []
            mask = (mapping['var_key'] > row['lb_clean']) & (mapping['var_key'] <= row['ub_clean'])
            return mapping.loc[mask, variable].tolist()
        df_bins['list_values'] = df_bins.apply(values_in, axis=1)
    df_bins = df_bins.sort_values(['lb_clean'], ascending=[True], na_position='first').reset_index(drop=True)
    return float(score), df_bins, track, var_type, raw_data


def rank_variables(X, y, mapper, regression=False):
    """Variables of a node ranked best-first (highest IV / lowest RMSE)."""
    rows = []
    for variable in X.columns:
        if extract_dtype(variable, mapper) not in ('numerical', 'categorical'):
            continue
        score, *_ = fine_bins(X, y, variable, mapper, regression)
        rows.append({'variable': variable, 'score': score})
    ranked = pd.DataFrame(rows, columns=['variable', 'score'])
    return ranked.sort_values('score', ascending=regression, kind='mergesort').reset_index(drop=True)


def node_slice(node_datasets, node_number, X_col, event_flag):
    rows = node_datasets[node_datasets.node_number == node_number]
    return rows[list(X_col)], rows[event_flag]

def iterate(df):
    """Enumerate candidate groupings of adjacent fine bins (one scenario per merge step)."""
    i = 2
    df['scenario'] = 0
    scenario = 0
    frames = []
    while i <= df.shape[0]:
        j = df.shape[0] - 1
        counter = 0
        while counter == 0:
            if df['group'][j] >= i and j > 0:
                j = j - 1
            elif j == 0:
                i = i + 1
                counter = 1
            else:
                if df['group'][j] == df['group'][j - 1] and j - 1 >= 0:
                    df.loc[j, "group"] = i
                    snapshot = df.copy()
                    snapshot['scenario'] = scenario
                    frames.append(snapshot)
                    scenario = scenario + 1
                    counter = 1
                else:
                    i = i + 1
                    counter = 1
    if not frames:
        return pd.DataFrame(columns=df.columns)
    return pd.concat(frames, axis=0)

def check_conditions(df, min_leaf_size, max_branches, monotonic):
    """Keep the scenarios whose groups satisfy max_branches, min_leaf_size and monotonicity."""
    if df.shape[0] == 0:
        return pd.DataFrame(columns=df.columns)
    values = df[['scenario', 'group', 'count', 'sum']].apply(pd.to_numeric)
    per_group = values.groupby(['scenario', 'group'])[['count', 'sum']].sum().reset_index()
    by_scenario = per_group.groupby('scenario')
    valid = (by_scenario['group'].max() <= max_branches) & (by_scenario['count'].min() >= min_leaf_size)
    if monotonic == 1:
        # Rank ordering is judged on the real bins only: a group made up of just
        # the Missing bin has no position on the variable's scale.
        real = values[(df['bins'].astype(str) != 'Missing').values]
        rates = real.groupby(['scenario', 'group'])[['count', 'sum']].sum().reset_index()
        rates = rates[rates['count'] > 0].sort_values(['scenario', 'group'])
        rates['rate'] = rates['sum'] / rates['count']
        mono = rates.groupby('scenario')['rate'].apply(
            lambda r: r.is_monotonic_increasing or r.is_monotonic_decreasing)
        valid &= mono.reindex(valid.index, fill_value=True).astype(bool)
    keep = set(valid[valid].index)
    return df[df['scenario'].isin(keep)]

def calc_entropy(df):
    df_rollup_1 = df.groupby(['scenario', 'group']).agg({'sum':"sum"})
    df_rollup_1.columns = ['events']
    df_rollup_2 = df.groupby(['scenario', 'group']).agg({'count':"sum"})
    df_rollup_2.columns = ['all_count']
    df_rollup_3 = df_rollup_1.join(df_rollup_2)
    df_rollup_3 = df_rollup_3.reset_index()
    df_rollup_3['p0']=df_rollup_3['events']/df_rollup_3['all_count']
    df_rollup_3['p1']=1-df_rollup_3['p0']
    df_rollup_3['l_p0']=df_rollup_3['p0'].apply(lambda x: 0 if x <= 0 else -1*x*math.log2(x))
    df_rollup_3['l_p1']=df_rollup_3['p1'].apply(lambda x: 0 if x <= 0 else -1*x*math.log2(x))
    df_rollup_3['entr']=df_rollup_3['l_p0']+df_rollup_3['l_p1']
    df_scen_rollup = df.groupby(['scenario']).agg({'count':"sum"})
    df_scen_rollup.columns = ['overall_count']
    df_rollup_4=df_rollup_3.join(df_scen_rollup)
    df_rollup_4['weights']=df_rollup_4['all_count']/df_rollup_4['overall_count']
    df_rollup_4['w_entr']=df_rollup_4['entr']*df_rollup_4['weights']
    df_summ = df_rollup_4.groupby(['scenario']).agg({'w_entr':"sum"})
    min_entropy = df_summ['w_entr'].min()
    best_scenario = df_summ[df_summ['w_entr'] == min_entropy].index[0]
    df_best = df[df['scenario'] == best_scenario]
    return df_best

def calc_gini(df):
    """Pick the scenario with the lowest weighted Gini impurity."""
    grouped = df.groupby(['scenario', 'group']).agg({'sum': "sum", 'count': "sum"}).reset_index()
    p1 = grouped['sum'] / grouped['count']
    grouped['gini'] = 1 - p1 ** 2 - (1 - p1) ** 2
    totals = grouped.groupby('scenario')['count'].transform('sum')
    grouped['w_gini'] = grouped['gini'] * grouped['count'] / totals
    summary = grouped.groupby('scenario')['w_gini'].sum()
    best_scenario = summary.idxmin()
    return df[df['scenario'] == best_scenario]

def calc_rmse(df, raw_data):
    df_rollup_1 = df.groupby(['scenario', 'group']).agg({'sum':"sum"})
    df_rollup_1.columns = ['events']
    df_rollup_2 = df.groupby(['scenario', 'group']).agg({'count':"sum"})
    df_rollup_2.columns = ['all_count']
    df_rollup_3 = df_rollup_1.join(df_rollup_2)
    df_rollup_3 = df_rollup_3.reset_index()
    df_rollup_3['average'] = df_rollup_3['events'] / df_rollup_3['all_count']
    scen_rmse = pd.DataFrame(columns=['scenario','rmse'])
    for i in df_rollup_3.scenario.unique():
        scen_table = df_rollup_3[df_rollup_3.scenario == i]
        bin_table = df[df.scenario == i]
        raw_data_2 = pd.merge(raw_data, bin_table[['bins','group']], on='bins', how='left')
        raw_data_3 = pd.merge(raw_data_2, scen_table[['group','average']], on='group', how='left')
        raw_data_3['se']=(raw_data_3['average']-raw_data_3['badflag'])*(raw_data_3['average']-raw_data_3['badflag'])
        rmse = np.sqrt(raw_data_3['se'].sum()/raw_data_3['se'].count())
        row_add = pd.DataFrame([i, rmse]).transpose()
        row_add.columns = ['scenario','rmse']
        scen_rmse = pd.concat([scen_rmse, row_add], axis=0)
    scen_rmse=scen_rmse.sort_values(['rmse'], ascending=[True])
    scen_rmse=scen_rmse.reset_index(drop=True)
    best_scenario = scen_rmse.iloc[0].scenario
    df_best = df[df['scenario'] == best_scenario]
    return df_best

def _make_contiguous(lower, upper):
    """Each bin starts where the previous one ends, so bins never overlap.

    Discrete values use ``(value - 1, value]`` as their fine bin, which overlaps
    for non-integer values closer than 1 apart (e.g. 0.5 and 0.7).
    """
    lower = list(lower)
    upper = list(upper)
    for i in range(1, len(lower)):
        lower[i] = upper[i - 1]
    return lower, upper


def rollup_best(df, track, var_type):
    df_missing = df[df.bins.astype(str)=='Missing'].reset_index(drop = True)
    df = df[df.bins.astype(str)!='Missing'].copy()
    if df.empty:
        raise ValueError("DataFrame is empty in coarse_classing")
    if 'lb_clean' not in df.columns or df['lb_clean'].isna().all():
        lower, upper = _bin_bounds(df['bins'], track)
        df['lb_clean'] = lower.values
        df['ub_clean'] = upper.values
    if var_type == 'categorical':
        df['list_values'] = df['list_values'].apply(as_value_list)
        df_clean=df.groupby(['group']).agg({'lb_clean':"min", 'ub_clean':"max", 'sum':"sum", 'count':"sum", 'list_values':"sum"})
    else:
        df_clean=df.groupby(['group']).agg({'lb_clean':"min", 'ub_clean':"max", 'sum':"sum", 'count':"sum"})
        df_clean = df_clean.sort_values('ub_clean')
        lower, upper = _make_contiguous(df_clean['lb_clean'], df_clean['ub_clean'])
        df_clean['lb_clean'] = lower
        df_clean['ub_clean'] = upper
        df_clean["list_values"] = [interval_label(lo, up) for lo, up in zip(lower, upper)]
    df_clean['variable']=df['variable'].iloc[0]
    df_clean['bad_rate']=df_clean['sum']/df_clean['count']
    df_clean_2=df_clean[['variable','lb_clean','ub_clean','sum','count','bad_rate', 'list_values']].copy()
    df_clean_2.columns = ['variable','lower_bound','upper_bound', 'events', 'all_records', 'event_rate', 'list_values']
    df_clean_2['missing']=0
    if df_missing.empty:
        return df_clean_2.reset_index(drop=True)
    group_label = df_missing['group'].iloc[0]
    missing_events = df_missing['sum'].iloc[0]
    missing_count = df_missing['count'].iloc[0]
    if group_label in df_clean_2.index:
        df_clean_2.loc[group_label, 'missing'] = 1
        df_clean_2.loc[group_label, 'events'] = df_clean_2.loc[group_label, 'events'] + missing_events
        df_clean_2.loc[group_label, 'all_records'] = df_clean_2.loc[group_label, 'all_records'] + missing_count
        df_clean_2['event_rate'] = df_clean_2['events'] / df_clean_2['all_records']
    else:
        missing_row = pd.DataFrame([{
            'variable': df_missing['variable'].iloc[0],
            'lower_bound': np.nan,
            'upper_bound': np.nan,
            'events': missing_events,
            'all_records': missing_count,
            'event_rate': missing_events / missing_count if missing_count else 0,
            'list_values': 'Missing' if var_type == 'numerical' else [],
            'missing': 1,
        }])
        df_clean_2 = pd.concat([df_clean_2, missing_row])
    return df_clean_2.reset_index(drop=True)


def fine_bins_output(df, var_type):
    """Fine bins returned unchanged when no coarse grouping satisfies the constraints."""
    out = df.copy()
    missing_mask = out['bins'].astype(str) == 'Missing'
    out['lower_bound'] = pd.to_numeric(out['lb_clean'], errors='coerce')
    out['upper_bound'] = pd.to_numeric(out['ub_clean'], errors='coerce')
    out.loc[missing_mask, ['lower_bound', 'upper_bound']] = np.nan
    out['missing'] = missing_mask.astype(int)
    out['event_rate'] = np.where(out['count'] > 0, out['sum'] / out['count'].where(out['count'] > 0, 1), 0)
    real = out[~missing_mask].sort_values('upper_bound')
    if var_type == 'numerical':
        lower, upper = _make_contiguous(real['lower_bound'], real['upper_bound'])
        real = real.assign(lower_bound=lower, upper_bound=upper,
                           list_values=[interval_label(lo, up) for lo, up in zip(lower, upper)])
        missing_rows = out[missing_mask].assign(list_values='Missing')
    else:
        real = real.assign(list_values=real['list_values'].apply(as_value_list))
        missing_rows = out[missing_mask].assign(list_values=[[] for _ in range(int(missing_mask.sum()))])
    out = pd.concat([real, missing_rows]).rename(columns={"sum": "events", "count": "all_records"})
    return out[['variable','lower_bound','upper_bound','events','all_records','event_rate','missing','list_values']].reset_index(drop=True)


def coarse_classing(df, min_leaf_size, max_branches, track, var_type, monotonic, criteria='entropy'):
    if df.empty:
        raise ValueError("No valid bins available for coarse classing")

    df['group'] = 1
    df_scenarios = iterate(df)
    df_valid = check_conditions(df_scenarios, min_leaf_size, max_branches, monotonic)
    if df_valid.shape[0] == 0:
        return fine_bins_output(df, var_type), 1, var_type
    if str(criteria).lower() == 'gini':
        df_best = calc_gini(df_valid)
    else:
        df_best = calc_entropy(df_valid)
    df_clean = rollup_best(df_best, track, var_type)
    return df_clean[['variable','lower_bound','upper_bound','events','all_records','event_rate','missing','list_values']], 0, var_type

def coarse_classing_regression(df, min_leaf_size, max_branches, track, var_type, raw_data, monotonic):
    if df.empty:
        raise ValueError("No valid bins available for coarse classing")

    df['group'] = 1
    df_scenarios = iterate(df)
    df_valid = check_conditions(df_scenarios, min_leaf_size, max_branches, monotonic)
    if df_valid.shape[0] == 0:
        return fine_bins_output(df, var_type), 1, var_type
    df_best = calc_rmse(df_valid, raw_data)
    df_clean = rollup_best(df_best, track, var_type)
    return df_clean[['variable','lower_bound','upper_bound','events','all_records','event_rate','missing','list_values']], 0, var_type

def add_nodes(df, parent_node, max_depth, min_node_split, error, node_master, node_datasets, event_flag, mapper, validate=False, created=None):
    node_master_fn = node_master.copy()
    node_datasets_fn = node_datasets.copy()
    if error == 1:
        node_master_fn.loc[node_master_fn['node_number'] == parent_node, 'leaf_flag'] = 1
        return node_master_fn, node_datasets_fn
    if df.shape[0] > MAX_BRANCHES_LIMIT:
        raise ValueError(
            f"A node can be split into at most {MAX_BRANCHES_LIMIT} branches; "
            f"{df.shape[0]} were requested. Merge some bins and try again."
        )
    if df.shape[0] < 2:
        raise ValueError("A split needs at least two branches.")

    rows = df.reset_index(drop=True)
    node_sp = node_datasets_fn[node_datasets_fn['node_number']==parent_node]
    splits = compute_splits(node_sp, rows, mapper)
    if validate:
        check_split_masks(node_sp, splits, rows['variable'].iloc[0])
    parent_row = node_master_fn.loc[node_master_fn['node_number'] == parent_node]
    if parent_row.empty:
        raise ValueError(f"Node {parent_node} does not exist.")
    parent_level = parent_row['level'].values[0]
    parent_branch = parent_row['branch'].values[0]
    child_level = parent_level + 1

    group = 0
    for i, (mask, node_rule, node_branch, list_values) in enumerate(splits):
        df_split = node_sp[mask]
        count = df_split.shape[0]
        lower = rows['lower_bound'].iloc[i]
        upper = rows['upper_bound'].iloc[i]
        if count == 0 and is_missing_only(lower, upper):
            if created is not None:
                created.append(None)
            continue  # a separate missing node for a node without missing values
        group += 1
        raw_missing = rows['missing'].iloc[i]
        missing = 1 if is_missing_only(lower, upper) else (0 if is_na_like(raw_missing) else int(raw_missing))
        variable = rows['variable'].iloc[i]
        new_node_number = node_master_fn['node_number'].max() + 1
        child_branch = round(parent_branch + (group/pow(10, child_level)), child_level)
        events = df_split[event_flag].sum()
        non_events = count - events
        event_rate = events / count if count else 0
        leaf_flag = 0 if (child_level < max_depth and count >= min_node_split) else 1
        lower_bound = np.nan if is_na_like(lower) else float(lower)
        upper_bound = np.nan if is_na_like(upper) else float(upper)
        for_node_append = pd.DataFrame([[new_node_number, parent_node, child_level, child_branch, leaf_flag, count, events, non_events, event_rate, variable, node_rule, node_branch, lower_bound, upper_bound, list_values, missing]],
                                       columns=['node_number','parent_node','level','branch','leaf_flag','count','events','non_events','event_rate', 'variable', 'node_rule', 'node_branch', 'lower_bound', 'upper_bound', 'list_values', 'missing'],
                                       dtype=object)
        node_master_fn = pd.concat([node_master_fn, for_node_append])
        if created is not None:
            created.append(new_node_number)
        df_split = df_split.copy()
        df_split.loc[:, 'node_number'] = new_node_number
        node_datasets_fn = pd.concat([node_datasets_fn, df_split])
    node_master_fn.loc[node_master_fn['node_number'] == parent_node, 'leaf_flag'] = 0
    return node_master_fn, node_datasets_fn

MAX_SPLIT_CANDIDATES = 10


def split_node(node_number, min_leaf_size, max_branches, max_depth, min_node_split, X_col, node_master, node_datasets, event_flag, mapper, regression_flag, monotonic, var_list, criteria='entropy'):
    """Split a node on the best variable that yields a valid split, else make it a leaf.

    Variables are tried in ranking order (IV / RMSE); if the best one cannot be
    grouped within min_leaf_size / max_branches / monotonic, the next one is
    tried (up to MAX_SPLIT_CANDIDATES) instead of stopping the branch.
    """
    leaf = lambda: add_nodes(None, node_number, max_depth, min_node_split, 1, node_master, node_datasets, event_flag, mapper)
    regression = regression_flag == 1
    if not regression:
        row = node_master[node_master['node_number'] == node_number]
        if not row.empty:
            events, count = float(row['events'].iloc[0]), float(row['count'].iloc[0])
            if events <= 0 or events >= count:
                return leaf()  # pure node: nothing to separate
    X, y = node_slice(node_datasets, node_number, X_col, event_flag)
    if X.empty or len(X.columns) == 0:
        return leaf()
    ranked = rank_variables(X, y, mapper, regression)
    candidates = [v for v in ranked['variable'] if v not in set(var_list)][:MAX_SPLIT_CANDIDATES]
    for variable in candidates:
        try:
            _score, df_bins, track, var_type, raw_data = fine_bins(X, y, variable, mapper, regression)
            if regression:
                df_out, error, _ = coarse_classing_regression(df_bins, min_leaf_size, max_branches, track, var_type, raw_data, monotonic)
            else:
                df_out, error, _ = coarse_classing(df_bins, min_leaf_size, max_branches, track, var_type, monotonic, criteria)
        except ValueError:
            continue  # e.g. a variable that is entirely missing in this node
        if error == 0 and df_out.shape[0] >= 2:
            return add_nodes(df_out, node_number, max_depth, min_node_split, 0, node_master, node_datasets, event_flag, mapper)
    return leaf()

def next_node_to_split(node_master, max_depth):
    node_to_split = 0
    parent_nodes = set(node_master['parent_node'].values)
    for idx, row in node_master.iterrows():
        if row['leaf_flag'] == 0 and row['level'] < max_depth and row['node_number'] not in parent_nodes:
            node_to_split = row['node_number']
            break
    return node_to_split

def build_tree(input_path, event_flag, max_depth, min_node_split, min_leaf_size, max_branches, mapper, regression_flag, monotonic, unique_var, criteria='entropy'):
    X_col, node_master, node_datasets = init_setup(input_path, event_flag, max_depth, min_node_split, min_leaf_size, max_branches)
    # The root is split only if it meets min_node_split / max_depth like any other node.
    if node_master['count'].iloc[0] < min_node_split or max_depth < 1:
        node_master['leaf_flag'] = 1
    while True:
        node_number = next_node_to_split(node_master, max_depth)
        if node_number == 0:
            break
        var_list = track_parents(node_master, node_number) if unique_var == 1 else []
        node_master, node_datasets = split_node(node_number, min_leaf_size, max_branches, max_depth, min_node_split, X_col, node_master, node_datasets, event_flag, mapper, regression_flag, monotonic, var_list, criteria)
    return node_master, node_datasets

def del_subtree(df, df_node, node_number):
    # Create a copy to avoid modifying the original DataFrame
    df_copy = df.copy()
    df_copy['branch_str'] = df_copy['branch'].apply(branch_str)
    filtered_df = df_copy[df_copy['node_number']==node_number]
    if filtered_df.empty:
        raise ValueError(f"Node {node_number} not found in del_subtree")
    str_del = filtered_df['branch_str'].iloc[0]
    df_copy['mark'] = (df_copy['branch_str'].str.startswith(str_del) & df_copy['branch_str'].ne(str_del)).astype(int)
    keep_list = df_copy[df_copy['mark'].isin([0])].node_number
    df_node_return = df_node[df_node['node_number'].isin(keep_list)].reset_index(drop=True)
    df_filtered = df_copy[df_copy['mark'].isin([0])].reset_index(drop=True)
    return df_filtered.drop(['branch_str','mark'], axis=1), df_node_return

def next_node_to_split_node(df, max_depth, node_number): ## df is node_master
    df['branch_str'] = df['branch'].apply(branch_str) ## helper columns; build_tree_node drops them
    filtered_df = df[df['node_number']==node_number]
    if filtered_df.empty:
        raise ValueError(f"Node {node_number} not found in next_node_to_split_node")
    str_del = filtered_df['branch_str'].iloc[0] ## identify the branch of the parent node to be split
    df['mark'] = df['branch_str'].str.startswith(str_del).astype(int) ## mark node_master for the correct branch only
    df_filtered = df[df['mark'].isin([1])] ## take only the marked nodes
    node_to_split = 0
    parent_nodes = set(df_filtered['parent_node'].values)
    for idx, row in df_filtered.iterrows():
        if row['leaf_flag'] == 0 and row['level'] < max_depth and row['node_number'] not in parent_nodes:
            node_to_split = row['node_number']
            break
    return node_to_split

def build_tree_node(input_path, event_flag, max_depth, min_node_split, min_leaf_size, max_branches, node_to_split, X_col, node_master, node_datasets, mapper, regression_flag, monotonic=0, unique_var=0, criteria='entropy'):
    # Each split either adds children or marks the node a leaf, so the loop always
    # terminates; the cap only guards against a corrupted node_master.
    root = node_master.loc[node_master['node_number'] == node_to_split]
    if not root.empty and (root['count'].iloc[0] < min_node_split or root['level'].iloc[0] >= max_depth):
        node_master = node_master.copy()
        node_master.loc[node_master['node_number'] == node_to_split, 'leaf_flag'] = 1
        return node_master, node_datasets
    iteration_count = 0
    max_iterations = 10000
    while iteration_count < max_iterations:
        node_number = next_node_to_split_node(node_master, max_depth, node_to_split)
        if node_number == 0:
            break
        iteration_count += 1
        var_list = track_parents(node_master, node_number) if unique_var == 1 else []
        node_master, node_datasets = split_node(node_number, min_leaf_size, max_branches, max_depth, min_node_split, X_col, node_master, node_datasets, event_flag, mapper, regression_flag, monotonic, var_list, criteria)
    node_master = node_master.drop(columns=[c for c in ('branch_str', 'mark') if c in node_master.columns])
    return node_master, node_datasets

def find_var(node_number, node_datasets, X_col, event_flag, mapper):
    X, y = node_slice(node_datasets, node_number, X_col, event_flag)
    ranked = rank_variables(X, y, mapper, regression=False)
    return ranked.rename(columns={'score': 'iv'})

def find_var_regression(node_number, node_datasets, X_col, event_flag, mapper):
    X, y = node_slice(node_datasets, node_number, X_col, event_flag)
    ranked = rank_variables(X, y, mapper, regression=True)
    return ranked.rename(columns={'score': 'rmse'})

def best_split(node_number, node_datasets, X_col, event_flag, variable_name, min_leaf_size, max_branches, mapper, monotonic=0, criteria='entropy'):
    X, y = node_slice(node_datasets, node_number, X_col, event_flag)
    _score, df_bins, track, var_type, _raw = fine_bins(X, y, variable_name, mapper)
    df_out, _error, _ = coarse_classing(df_bins, min_leaf_size, max_branches, track, var_type, monotonic, criteria)
    return df_out

def best_split_regression(node_number, node_datasets, X_col, event_flag, variable_name, min_leaf_size, max_branches, mapper, monotonic=0):
    X, y = node_slice(node_datasets, node_number, X_col, event_flag)
    _score, df_bins, track, var_type, raw_data = fine_bins(X, y, variable_name, mapper, regression=True)
    df_out, _error, _ = coarse_classing_regression(df_bins, min_leaf_size, max_branches, track, var_type, raw_data, monotonic)
    return df_out

def eval_split(node_number, node_datasets, event_flag, df, mapper):
    """Records / events / rate for each candidate split row (same rules as add_nodes)."""
    node_sp = node_datasets[node_datasets["node_number"] == node_number]
    rows = df.reset_index(drop=True)
    records = []
    for i, (mask, _rule, _branch, list_values) in enumerate(compute_splits(node_sp, rows, mapper)):
        df_split = node_sp[mask]
        all_records = df_split.shape[0]
        events = df_split[event_flag].sum()
        lower = rows['lower_bound'].iloc[i]
        upper = rows['upper_bound'].iloc[i]
        raw_missing = rows['missing'].iloc[i]
        records.append({
            'all_records': all_records,
            'event_rate': events / all_records if all_records else 0,
            'events': events,
            'lower_bound': None if is_na_like(lower) else float(lower),
            'upper_bound': None if is_na_like(upper) else float(upper),
            'variable': rows['variable'].iloc[i],
            'list_values': list_values,
            'missing': 1 if is_missing_only(lower, upper) else (0 if is_na_like(raw_missing) else int(raw_missing)),
        })
    return pd.DataFrame(records, columns=['all_records', 'event_rate', 'events', 'lower_bound', 'upper_bound', 'variable', 'list_values', 'missing'])

SPLIT_COLUMNS = ['variable', 'lower_bound', 'upper_bound', 'list_values', 'missing']


def subtree_spec(node_master, node_number):
    """Nested split definition below ``node_number``: [(split_rows, [child_spec, ...])]."""
    children = node_master[node_master['parent_node'] == node_number].sort_values('branch')
    if children.empty:
        return None
    return (children[SPLIT_COLUMNS].reset_index(drop=True),
            [subtree_spec(node_master, child) for child in children['node_number']])


def apply_spec(spec, node_number, node_master, node_datasets, max_depth, min_node_split, target, mapper):
    if spec is None:
        return node_master, node_datasets
    rows, child_specs = spec
    created = []
    node_master, node_datasets = add_nodes(rows, node_number, max_depth, min_node_split, 0, node_master,
                                           node_datasets, target, mapper, validate=True, created=created)
    for new_child, child_spec in zip(created, child_specs):
        if new_child is not None:
            node_master, node_datasets = apply_spec(child_spec, new_child, node_master, node_datasets,
                                                    max_depth, min_node_split, target, mapper)
    return node_master, node_datasets

def copy_node_wrapper(from_node, to_node, node_master, node_datasets, max_depth, min_node_split, target, mapper):
    """Replace ``to_node``'s subtree with a copy of ``from_node``'s splits.

    The source subtree is captured before anything is deleted, so pasting onto
    an ancestor of the copied node works. Splits are re-applied to the target's
    own records; a categorical split whose values do not cover the target's
    records is rejected rather than silently dropping records.
    """
    numbers = set(node_master['node_number'])
    if from_node not in numbers:
        raise ValueError(f"The copied node {from_node} no longer exists. Copy it again.")
    if to_node not in numbers:
        raise ValueError(f"Node {to_node} does not exist.")
    branches = node_master.set_index('node_number')['branch']
    source, target_branch = branch_str(branches[from_node]), branch_str(branches[to_node])
    if target_branch.startswith(source):
        raise ValueError("Cannot paste a subtree into itself or one of its own descendants.")
    spec = subtree_spec(node_master, from_node)
    if spec is None:
        raise ValueError(f"Node {from_node} has no subtree to copy.")
    node_master, node_datasets = del_subtree(node_master, node_datasets, to_node)
    node_master, node_datasets = apply_spec(spec, to_node, node_master, node_datasets, max_depth, min_node_split, target, mapper)
    node_master.loc[node_master['node_number'] == to_node, 'leaf_flag'] = 0
    return node_master, node_datasets

MAX_LABEL_LENGTH = 100


def add_label(node_number, label, node_master):
    if node_number not in set(node_master['node_number']):
        raise ValueError(f"Node {node_number} does not exist.")
    label = '' if label is None else str(label).strip()
    if len(label) > MAX_LABEL_LENGTH:
        raise ValueError(f"Labels can be at most {MAX_LABEL_LENGTH} characters.")
    node_master.loc[node_master['node_number'] == node_number, 'node_label'] = label
    return node_master

def add_node_init(df, parent_node, df_for_tree, node_datasets_new, mapper):
    """Re-assign the parent's records to its children (rederivation path)."""
    node_sp = node_datasets_new[node_datasets_new['node_number']==parent_node]
    rows = df.reset_index(drop=True)
    for variable in rows['variable'].unique():
        if variable not in node_sp.columns:
            raise ValueError(f"Variable '{variable}' not found in node_sp columns")
    pieces = [node_datasets_new]
    for i, (mask, _rule, _branch, _values) in enumerate(compute_splits(node_sp, rows, mapper)):
        df_split = node_sp[mask].copy()
        df_split['node_number'] = rows['node_number'].iloc[i]
        pieces.append(df_split)
    return pd.concat(pieces)

def create_node_datasets(df_for_tree, mapper, node_master):
    """Rebuild every node's records by replaying the splits from the root down.

    Parents are processed top-down (by level), so the result does not depend on
    the row order of node_master. Errors are raised, never skipped: a silently
    skipped parent would leave its children with no records.
    """
    node_datasets = df_for_tree.copy()
    node_datasets['node_number'] = 1
    if node_master is None or len(node_master) == 0 or 'parent_node' not in node_master.columns:
        return node_master, node_datasets
    columns = ['node_number', 'variable', 'lower_bound', 'upper_bound', 'list_values', 'missing']
    children = node_master[node_master['parent_node'] > 0]
    if children.empty:
        return node_master, node_datasets
    levels = node_master.set_index('node_number')['level']
    parents = sorted(children['parent_node'].unique(), key=lambda n: (float(levels.get(n, 0)), n))
    for parent in parents:
        split = children[children['parent_node'] == parent].sort_values('branch')[columns]
        node_datasets = add_node_init(split, parent, df_for_tree, node_datasets, mapper)
    return node_master, node_datasets

