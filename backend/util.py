import pandas as pd
import numpy as np
import math
import re
import warnings
warnings.filterwarnings('ignore')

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
    if pd.api.types.is_numeric_dtype(dtype):
        return 'numerical'
    elif pd.api.types.is_datetime64_any_dtype(dtype):
        return 'datetime'
    else:
        return 'categorical'

def extract_dtype(variable, mapper):
    print(f"extract_dtype called with variable: '{variable}'")
    print(f"Mapper columns: {list(mapper['column_name'])}")
    
    filtered_mapper = mapper[mapper['column_name']==variable]
    if filtered_mapper.empty:
        print(f"ERROR: Variable '{variable}' not found in mapper!")
        print(f"Available variables in mapper: {list(mapper['column_name'])}")
        print(f"Mapper shape: {mapper.shape}")
        print(f"Mapper contents: {mapper}")
        raise ValueError(f"Variable '{variable}' not found in mapper")
    return filtered_mapper['datatype'].iloc[0]

def var_key_cat(X, y, var_name):
    data=pd.DataFrame(X[var_name])
    data['badflag']=y
    df_rollup_1 = data.groupby([var_name])['badflag'].agg(events="sum", all_records="count")
    df_rollup_1['event_rate']=df_rollup_1['events']/df_rollup_1['all_records']
    df_rollup_1 = df_rollup_1.sort_values('event_rate')
    df_rollup_1 = df_rollup_1.reset_index()
    df_rollup_1 = df_rollup_1.reset_index()
    df_rollup_1 = df_rollup_1.rename(columns = {'index':'var_key'})
    data = data.merge(df_rollup_1[['var_key', var_name]], on=var_name, how='left')
    data = data.sort_values('var_key').reset_index(drop=True)
    return data, df_rollup_1[['var_key', var_name]]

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

def calc_iv(node_number, node_datasets, X_col, event_flag, mapper, var_list):
    print(f"calc_iv called with node_number: {node_number}")
    print(f"node_datasets shape: {node_datasets.shape}")
    print(f"node_datasets columns: {list(node_datasets.columns)}")
    print(f"X_col: {list(X_col)}")
    print(f"event_flag: {event_flag}")
    print(f"mapper columns: {list(mapper['column_name'])}")
    
    df_iv=pd.DataFrame([0,0]).transpose()
    df_iv.columns=['variable','iv']
    X = node_datasets[node_datasets.node_number==node_number][X_col]
    y = node_datasets[node_datasets.node_number==node_number][event_flag]
    
    print(f"X shape: {X.shape}")
    print(f"X columns: {list(X.columns)}")
    print(f"y shape: {y.shape}")
    
    if X.empty:
        print("ERROR: X is empty - no features to process!")
        raise ValueError("No features available for node processing")
    
    if len(X.columns) == 0:
        print("ERROR: X has no columns - no features to process!")
        raise ValueError("No feature columns available for node processing")
    
    for i in X.columns:
        print(f"Processing variable: '{i}'")
        if extract_dtype(i, mapper) == 'numerical':
            iv_calc, df_bins, track = add_bins(X, y, str(i))
            df_new=pd.DataFrame([i,iv_calc]).transpose()
            df_new.columns=['variable','iv']
            df_iv=pd.concat([df_new, df_iv], axis=0)
        elif extract_dtype(i, mapper) == 'categorical':
            df_mod, mapping = var_key_cat(X, y, str(i))
            iv_calc, df_bins, track = add_bins(df_mod, df_mod.badflag, 'var_key')
            df_new=pd.DataFrame([i,iv_calc]).transpose()
            df_new.columns=['variable','iv']
            df_iv=pd.concat([df_new, df_iv], axis=0)
    df_iv=df_iv.sort_values(['iv'], ascending=[False])
    df_iv=df_iv.reset_index(drop=True)
    
    # Remove the dummy row (0,0) that was added at the beginning
    df_iv = df_iv[df_iv['variable'] != 0].reset_index(drop=True)
    
    if df_iv.empty or len(df_iv) == 0:
        print("ERROR: df_iv is empty - no variables were processed!")
        raise ValueError("No variables available for IV calculation")
    
    eligible = df_iv[~df_iv['variable'].isin(list(var_list))]
    if eligible.empty:
        raise NoEligibleVariable("Every variable has already been used in this branch")
    top_iv = eligible.iloc[0].variable
    if extract_dtype(top_iv, mapper) == 'numerical':
        iv_calc, df_bins, track = add_bins(X, y, top_iv)
        df_bins["list_values"] = df_bins["bins"]
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index(drop=True)
        var_type = 'numerical'
    elif extract_dtype(top_iv, mapper) == 'categorical':
        df_mod, mapping = var_key_cat(X, y, top_iv)
        mapping["var_key"] = pd.to_numeric(mapping["var_key"])
        iv_calc, df_bins, track = add_bins(df_mod, df_mod.badflag, 'var_key')
        df_bins['variable'] = top_iv
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index(drop=True)
        def get_values(row):
            return mapping[(mapping["var_key"] > row["lb_clean"]) &(mapping["var_key"] <= row["ub_clean"])][top_iv].to_list()
        df_bins["list_values"] = df_bins.apply(get_values, axis=1)
        var_type = 'categorical'
    return top_iv, iv_calc, df_bins, track, var_type

def calc_iv_regression(node_number, node_datasets, X_col, event_flag, mapper, var_list):

    df_iv=pd.DataFrame([0,0]).transpose()
    df_iv.columns=['variable','rmse']
    X = node_datasets[node_datasets.node_number==node_number][X_col]
    y = node_datasets[node_datasets.node_number==node_number][event_flag]
    
    if X.empty:
        print("ERROR: X is empty - no features to process!")
        raise ValueError("No features available for node processing")
    
    if len(X.columns) == 0:
        print("ERROR: X has no columns - no features to process!")
        raise ValueError("No feature columns available for node processing")
    
    for i in X.columns:
        if extract_dtype(i, mapper) == 'numerical':
            rmse, df_bins, track, raw_data = add_bins_regression(X, y, str(i))
            df_new=pd.DataFrame([i,rmse]).transpose()
            df_new.columns=['variable','rmse']
            df_iv=pd.concat([df_new, df_iv], axis=0)
        elif extract_dtype(i, mapper) == 'categorical':
            df_mod, mapping = var_key_cat(X, y, str(i))
            rmse, df_bins, track, raw_data = add_bins_regression(df_mod, df_mod.badflag, 'var_key')
            df_new=pd.DataFrame([i,rmse]).transpose()
            df_new.columns=['variable','rmse']
            df_iv=pd.concat([df_new, df_iv], axis=0)
    df_iv=df_iv.sort_values(['rmse'], ascending=[True]) ## need lowest RMSE for regression
    df_iv=df_iv.reset_index(drop=True)
    # Remove the dummy row (0,0) that was added at the beginning
    df_iv = df_iv[df_iv['variable'] != 0].reset_index(drop=True)
    
    if df_iv.empty or len(df_iv) == 0:
        print("ERROR: df_iv is empty - no variables were processed!")
        raise ValueError("No variables available for IV calculation")
    
    eligible = df_iv[~df_iv['variable'].isin(list(var_list))]
    if eligible.empty:
        raise NoEligibleVariable("Every variable has already been used in this branch")
    top_iv = eligible.iloc[0].variable
    if extract_dtype(top_iv, mapper) == 'numerical':
        rmse, df_bins, track, raw_data = add_bins_regression(X, y, top_iv)
        df_bins["list_values"] = df_bins["bins"]
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index(drop=True)
        var_type = 'numerical'
    elif extract_dtype(top_iv, mapper) == 'categorical':
        df_mod, mapping = var_key_cat(X, y, top_iv)
        mapping["var_key"] = pd.to_numeric(mapping["var_key"])
        rmse, df_bins, track, raw_data = add_bins_regression(df_mod, df_mod.badflag, 'var_key')
        df_bins['variable'] = top_iv
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index(drop=True)
        def get_values(row):
            return mapping[(mapping["var_key"] > row["lb_clean"]) &(mapping["var_key"] <= row["ub_clean"])][top_iv].to_list()
        df_bins["list_values"] = df_bins.apply(get_values, axis=1)
        var_type = 'categorical'
    return top_iv, rmse, df_bins, track, var_type, raw_data

def iterate(df):
    i=2
    df['scenario']=0
    scenario = 0
    df_out = pd.DataFrame(columns = df.columns)
    while i<=df.shape[0]:
        j=df.shape[0]-1
        counter = 0
        while counter == 0:
            if df['group'][j] >= i and j > 0:
                j = j-1
            elif j == 0:
                i=i+1
                counter = 1
            else:
                if df['group'][j]==df['group'][j-1] and j-1 >= 0:
                    df.loc[j, "group"] = i
                    df_2 = df
                    df_2['scenario'] = scenario
                    df_out = pd.concat([df_out, df_2], axis = 0)
                    scenario = scenario + 1
                    counter = 1
                else:
                    i=i+1
                    counter = 1
    return df_out

def check_conditions(df, min_leaf_size, max_branches, monotonic):
    df_out = pd.DataFrame(columns = df.columns)
    if df.shape[0]==0:
        return df_out
    else:
        for i in range(df['scenario'].max()+1):
            df_small = df[df.scenario == i]
            if df_small['group'].max() <= max_branches:
                branch_valid = 1
            else:
                branch_valid = 0
            df_count = df_small.groupby('group', as_index='False').agg({'count':"sum", 'sum':"sum"})
            df_count['average']=df_count['sum']/df_count['count']
            df_count = df_count.sort_values('group')
            # Rank ordering is judged on the real bins only: a group made up of just
            # the Missing bin has no position on the variable's scale.
            non_missing = df_small[df_small['bins'].astype(str) != 'Missing']
            df_mono = non_missing.groupby('group').agg({'count': "sum", 'sum': "sum"}).sort_index()
            df_mono = df_mono[df_mono['count'] > 0]
            rates = df_mono['sum'] / df_mono['count']
            is_increasing = rates.is_monotonic_increasing
            is_decreasing = rates.is_monotonic_decreasing
            if df_count['count'].min() >= min_leaf_size:
                leaf_valid = 1
            else:
                leaf_valid = 0
            if monotonic == 1 and is_increasing == 0 and is_decreasing == 0:
                monotonic_valid = 0
            else:
                monotonic_valid = 1
            if branch_valid == 1 and leaf_valid == 1 and monotonic_valid == 1:
                df_out = pd.concat([df_out, df_small], axis = 0)
        return df_out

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
        print("ERROR: df is empty in coarse_classing!")
        raise ValueError("DataFrame is empty in coarse_classing")
    if track == 1:
        bounds = df['bins'].astype(str).str.split(',', n=1, expand=True)
        df['lb_clean'] = pd.to_numeric(bounds[0].str.replace(r'[^-+.0-9eE]', '', regex=True), errors='coerce')
        df['ub_clean'] = pd.to_numeric(bounds[1].str.replace(r'[^-+.0-9eE]', '', regex=True), errors='coerce')
    else:
        df['lb_clean'] = pd.to_numeric(df['bins'], errors='coerce')-1
        df['ub_clean'] = pd.to_numeric(df['bins'], errors='coerce')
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
        print("ERROR: df is empty after removing missing values!")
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
        print("ERROR: df is empty after removing missing values!")
        raise ValueError("No valid bins available for coarse classing")

    df['group'] = 1
    df_scenarios = iterate(df)
    df_valid = check_conditions(df_scenarios, min_leaf_size, max_branches, monotonic)
    if df_valid.shape[0] == 0:
        return fine_bins_output(df, var_type), 1, var_type
    df_best = calc_rmse(df_valid, raw_data)
    df_clean = rollup_best(df_best, track, var_type)
    return df_clean[['variable','lower_bound','upper_bound','events','all_records','event_rate','missing','list_values']], 0, var_type

def add_nodes(df, parent_node, max_depth, min_node_split, error, node_master, node_datasets, event_flag, mapper):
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
    parent_row = node_master_fn.loc[node_master_fn['node_number'] == parent_node]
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
        df_split = df_split.copy()
        df_split.loc[:, 'node_number'] = new_node_number
        node_datasets_fn = pd.concat([node_datasets_fn, df_split])
    node_master_fn.loc[node_master_fn['node_number'] == parent_node, 'leaf_flag'] = 0
    return node_master_fn, node_datasets_fn

def split_node(node_number, min_leaf_size, max_branches, max_depth, min_node_split, X_col, node_master, node_datasets, event_flag, mapper, regression_flag, monotonic, var_list, criteria='entropy'):
    if regression_flag != 1:
        row = node_master[node_master['node_number'] == node_number]
        if not row.empty:
            events, count = float(row['events'].iloc[0]), float(row['count'].iloc[0])
            if events <= 0 or events >= count:
                # Pure node (all events or no events): nothing to split, make it a leaf.
                return add_nodes(None, node_number, max_depth, min_node_split, 1, node_master, node_datasets, event_flag, mapper)
    try:
        if regression_flag == 1:
            top_iv, iv_calc, df_iv, track, var_type, raw_data = calc_iv_regression(node_number, node_datasets, X_col, event_flag, mapper, var_list)
            df_out, error, var_type = coarse_classing_regression(df_iv, min_leaf_size, max_branches, track, var_type, raw_data, monotonic)
        else:
            top_iv, iv_calc, df_iv, track, var_type = calc_iv(node_number, node_datasets, X_col, event_flag, mapper, var_list)
            df_out, error, var_type = coarse_classing(df_iv, min_leaf_size, max_branches, track, var_type, monotonic, criteria)
    except NoEligibleVariable:
        df_out, error = None, 1
    if error == 0 and df_out.shape[0] < 2:
        error = 1  # nothing to split into
    return add_nodes(df_out, node_number, max_depth, min_node_split, error, node_master, node_datasets, event_flag, mapper)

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
        print(f"ERROR: Node {node_number} not found in del_subtree!")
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
        print(f"ERROR: Node {node_number} not found in next_node_to_split_node!")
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
    print(f"build_tree_node completed after {iteration_count} iterations")
    node_master = node_master.drop(columns=[c for c in ('branch_str', 'mark') if c in node_master.columns])
    return node_master, node_datasets

def find_var(node_number, node_datasets, X_col, event_flag, mapper):
    X = node_datasets[node_datasets.node_number==node_number][X_col]
    y = node_datasets[node_datasets.node_number==node_number][event_flag]
    rows = []
    for i in X.columns:
        dtype = extract_dtype(i, mapper)
        if dtype == 'numerical':
            iv_calc, df_bins, track = add_bins(X, y, str(i))
        elif dtype == 'categorical':
            df_mod, mapping = var_key_cat(X, y, str(i))
            iv_calc, df_bins, track = add_bins(df_mod, df_mod.badflag, 'var_key')
        else:
            continue
        rows.append({'variable': i, 'iv': float(iv_calc)})
    df_iv = pd.DataFrame(rows, columns=['variable', 'iv'])
    return df_iv.sort_values('iv', ascending=False).reset_index(drop=True)

def find_var_regression(node_number, node_datasets, X_col, event_flag, mapper):
    X = node_datasets[node_datasets.node_number==node_number][X_col]
    y = node_datasets[node_datasets.node_number==node_number][event_flag]
    rows = []
    for i in X.columns:
        dtype = extract_dtype(i, mapper)
        if dtype == 'numerical':
            rmse, df_bins, track, raw_data = add_bins_regression(X, y, str(i))
        elif dtype == 'categorical':
            df_mod, mapping = var_key_cat(X, y, str(i))
            rmse, df_bins, track, raw_data = add_bins_regression(df_mod, df_mod.badflag, 'var_key')
        else:
            continue
        rows.append({'variable': i, 'rmse': float(rmse)})
    df_iv = pd.DataFrame(rows, columns=['variable', 'rmse'])
    return df_iv.sort_values('rmse', ascending=True).reset_index(drop=True)

def best_split(node_number, node_datasets, X_col, event_flag, variable_name, min_leaf_size, max_branches, mapper, monotonic=0, criteria='entropy'):
    X = node_datasets[node_datasets.node_number==node_number][X_col]
    y = node_datasets[node_datasets.node_number==node_number][event_flag]
    if extract_dtype(variable_name, mapper) == 'numerical':
        iv_calc, df_bins, track = add_bins(X, y, variable_name)
        df_bins["list_values"] = df_bins["bins"]
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index()
        var_type = 'numerical'
    elif extract_dtype(variable_name, mapper) == 'categorical':
        df_mod, mapping = var_key_cat(X, y, variable_name)
        mapping["var_key"] = pd.to_numeric(mapping["var_key"])
        iv_calc, df_bins, track = add_bins(df_mod, df_mod.badflag, 'var_key')
        df_bins['variable'] = variable_name
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)), errors='coerce')
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)), errors='coerce')
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = pd.to_numeric(df_bins['lower_bound'], errors='coerce')
            df_bins['ub_clean'] = pd.to_numeric(df_bins['upper_bound'], errors='coerce')

        # Guard Missing rows: ensure their clean bounds are NaN so we won't range-match
        try:
            missing_mask = df_bins['bins'].astype(str) == 'Missing'
            df_bins.loc[missing_mask, ['lb_clean','ub_clean']] = np.nan
        except Exception:
            pass

        def get_values(row):
            lb = row['lb_clean']
            ub = row['ub_clean']
            # If bounds are NaN (e.g., Missing), return empty; handled downstream
            if pd.isna(lb) or pd.isna(ub):
                return []
            mask = (mapping["var_key"] > float(lb)) & (mapping["var_key"] <= float(ub))
            vals = mapping.loc[mask, variable_name].tolist()
            # Flatten any array-like to scalars
            flat = []
            for v in vals:
                if isinstance(v, (np.ndarray, pd.Series, list, tuple)):
                    flat.extend(np.array(v).ravel().tolist())
                else:
                    flat.append(v)
            return flat

        df_bins["list_values"] = df_bins.apply(get_values, axis=1)
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index(drop=True)
        var_type = 'categorical'
    df_out, error, var_type = coarse_classing(df_bins, min_leaf_size, max_branches, track, var_type, monotonic, criteria)
    return df_out

def best_split_regression(node_number, node_datasets, X_col, event_flag, variable_name, min_leaf_size, max_branches, mapper, monotonic=0):
    X = node_datasets[node_datasets.node_number==node_number][X_col]
    y = node_datasets[node_datasets.node_number==node_number][event_flag]
    if extract_dtype(variable_name, mapper) == 'numerical':
        rmse, df_bins, track, raw_data = add_bins_regression(X, y, variable_name)
        df_bins["list_values"] = df_bins["bins"]
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index()
        var_type = 'numerical'
    elif extract_dtype(variable_name, mapper) == 'categorical':
        df_mod, mapping = var_key_cat(X, y, variable_name)
        mapping["var_key"] = pd.to_numeric(mapping["var_key"])
        rmse, df_bins, track, raw_data = add_bins_regression(df_mod, df_mod.badflag, 'var_key')
        df_bins['variable'] = variable_name
        if track == 1:
            df_bins[['lower_bound','upper_bound']] = df_bins['bins'].astype(str).str.split(',',expand=True)
            df_bins[['lower_bound','upper_bound']] = df_bins[['lower_bound','upper_bound']].fillna("")
            df_bins['lb_clean']=pd.to_numeric(df_bins['lower_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
            df_bins['ub_clean']=pd.to_numeric(df_bins['upper_bound'].apply(lambda x: re.sub(r'[^-.0-9\s]','',x)))
        else:
            df_bins['lower_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")-1
            df_bins['upper_bound'] = pd.to_numeric(df_bins['bins'], errors="coerce")
            df_bins['lb_clean'] = df_bins['lower_bound']
            df_bins['ub_clean'] = df_bins['upper_bound']
        df_bins=df_bins.sort_values(['lb_clean'], ascending=[True])
        df_bins=df_bins.reset_index(drop=True)
        def get_values(row):
            return mapping[(mapping["var_key"] > row["lb_clean"]) &(mapping["var_key"] <= row["ub_clean"])][variable_name].to_list()
        df_bins["list_values"] = df_bins.apply(get_values, axis=1)
        var_type = 'categorical'
    df_out, error, var_type = coarse_classing_regression(df_bins, min_leaf_size, max_branches, track, var_type, raw_data, monotonic)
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

def copy_node(from_node, to_node, node_master, node_datasets, max_depth, min_node_split, target, mapper):
    node_master['branch_str'] = node_master['branch'].apply(branch_str)
    
    # Check if from_node exists
    from_node_exists = node_master[node_master.node_number==from_node].shape[0] > 0
    if not from_node_exists:
        print(f"Error: from_node {from_node} does not exist")
        return node_master, node_datasets
    
    # Check if to_node exists
    to_node_exists = node_master[node_master.node_number==to_node].shape[0] > 0
    if not to_node_exists:
        print(f"Error: to_node {to_node} does not exist")
        return node_master, node_datasets
    
    if node_master[node_master.parent_node==from_node].shape[0] == 0:
        return node_master, node_datasets
    else:
        df = node_master[node_master.parent_node == from_node][['variable','lower_bound', 'upper_bound', 'list_values', 'missing']]
        node_master, node_datasets = add_nodes(df, to_node, max_depth, min_node_split, 0, node_master, node_datasets, target, mapper)
        node_master['branch_str'] = node_master['branch'].apply(branch_str)
        children = node_master[node_master.parent_node==from_node].node_number.tolist()
        
        # Get branch strings with error checking
        from_branch_df = node_master[node_master.node_number==from_node][['branch_str']]
        to_branch_df = node_master[node_master.node_number==to_node][['branch_str']]
        
        if from_branch_df.shape[0] == 0:
            print(f"Error: Could not find branch_str for from_node {from_node}")
            return node_master, node_datasets
            
        if to_branch_df.shape[0] == 0:
            print(f"Error: Could not find branch_str for to_node {to_node}")
            return node_master, node_datasets
            
        from_branch = from_branch_df.iloc[0, 0]
        to_branch = to_branch_df.iloc[0, 0]
        
        for i in children:
            if node_master[node_master.parent_node==i].shape[0] > 0:
                child_branch_df = node_master[node_master.node_number==i][['branch_str']]
                if child_branch_df.shape[0] == 0:
                    print(f"Error: Could not find branch_str for child node {i}")
                    continue
                    
                child_branch = child_branch_df.iloc[0, 0]
                new_child_branch = to_branch + child_branch[len(from_branch):]
                print("new_child_branch", new_child_branch)
                
                new_node_df = node_master[node_master.branch_str==new_child_branch][['node_number']]
                if new_node_df.shape[0] == 0:
                    print(f"Error: Could not find new_node for branch_str {new_child_branch}")
                    continue
                    
                new_node = new_node_df.iloc[0, 0]
                print(i, new_node)
                node_master, node_datasets = copy_node(i, new_node, node_master, node_datasets, max_depth, min_node_split, target, mapper)
        return node_master, node_datasets
    
def copy_node_wrapper(from_node, to_node, node_master, node_datasets, max_depth, min_node_split, target, mapper):
    branches = node_master.set_index('node_number')['branch']
    if from_node in branches.index and to_node in branches.index:
        source, target_branch = branch_str(branches[from_node]), branch_str(branches[to_node])
        if target_branch.startswith(source):
            raise ValueError("Cannot paste a subtree into itself or one of its own descendants.")
    node_master, node_datasets = copy_node(from_node, to_node, node_master, node_datasets, max_depth, min_node_split, target, mapper)
    
    # Update leaf_flag for the target node - if it now has children, it's no longer a leaf
    has_children = node_master[node_master.parent_node == to_node].shape[0] > 0
    if has_children:
        node_master.loc[node_master['node_number'] == to_node, 'leaf_flag'] = 0
    
    # Clean up any temporary columns that might have been created
    columns_to_drop = ['branch_str', 'mark']
    existing_columns_to_drop = [col for col in columns_to_drop if col in node_master.columns]
    
    if existing_columns_to_drop:
        node_master = node_master.drop(existing_columns_to_drop, axis=1)
    
    return node_master, node_datasets

def add_label(node_number, label, node_master):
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
    try:
        print(f"create_node_datasets called with:")
        print(f"  df_for_tree columns: {list(df_for_tree.columns)}")
        print(f"  df_for_tree shape: {df_for_tree.shape}")
        print(f"  node_master columns: {list(node_master.columns)}")
        print(f"  node_master shape: {node_master.shape}")
        print(f"  mapper columns: {list(mapper.columns)}")
        
        node_datasets = df_for_tree.copy()
        node_datasets['node_number']=1
        print(f"Created node_datasets with node_number column")
        
        # Check if required columns exist in node_master
        required_cols = ['node_number','variable','lower_bound','upper_bound','list_values','missing']
        missing_cols = [col for col in required_cols if col not in node_master.columns]
        if missing_cols:
            print(f"Warning: Missing columns in node_master: {missing_cols}")
            # Add missing columns with default values
            for col in missing_cols:
                if col == 'lower_bound' or col == 'upper_bound':
                    node_master[col] = 0
                elif col == 'missing':
                    node_master[col] = 0
                elif col == 'list_values':
                    node_master[col] = ''
                else:
                    node_master[col] = ''
        
        print(f"Processing parent nodes...")
        parent_nodes = node_master['parent_node'].unique().tolist()
        print(f"Parent nodes to process: {parent_nodes}")
        
        for i in parent_nodes:
            if i > 0:
                try:
                    print(f"Processing parent node {i}...")
                    add_node_df = node_master[node_master['parent_node']==i][['node_number','variable','lower_bound','upper_bound','list_values','missing']]
                    print(f"add_node_df shape: {add_node_df.shape}")
                    print(f"add_node_df columns: {list(add_node_df.columns)}")
                    node_datasets = add_node_init(add_node_df, i, df_for_tree, node_datasets, mapper)
                    print(f"Successfully processed parent node {i}")
                except Exception as e:
                    print(f"Error processing parent node {i}: {e}")
                    import traceback
                    print(f"Traceback: {traceback.format_exc()}")
                    continue
        print(f"create_node_datasets completed successfully")
        return node_master, node_datasets
    except Exception as e:
        print(f"Error in create_node_datasets: {e}")
        import traceback
        print(f"Traceback: {traceback.format_exc()}")
        # Return minimal datasets
        node_datasets = df_for_tree.copy()
        node_datasets['node_number'] = 1
        return node_master, node_datasets
