/**
 * Python / SQL scoring code for a decision tree.
 *
 * Generated from each node's structured split (variable, bounds, category list,
 * missing flag) with exactly the semantics of the backend's compute_splits:
 * among a node's numeric branches the first is `x <= upper`, the last is
 * `x > lower` (open-ended), the rest `lower < x <= upper`; a branch without
 * bounds holds only missing values; `missing = 1` adds missing values to a branch.
 *
 * Self-contained (no imports) so it can be unit-tested directly.
 */

export interface ExportNode {
  node_number: number;
  parent_node: number;
  variable: string;
  lower_bound?: unknown;
  upper_bound?: unknown;
  list_values?: unknown;
  missing?: unknown;
}

type Condition =
  | { kind: 'missing'; variable: string }
  | { kind: 'le' | 'gt'; variable: string; value: number; missing: boolean }
  | { kind: 'range'; variable: string; lower: number; upper: number; missing: boolean }
  | { kind: 'in'; variable: string; values: Array<string | number>; missing: boolean };

const isBlank = (v: unknown) => v === null || v === undefined || v === '' ||
  (typeof v === 'number' && Number.isNaN(v));

const childrenOf = (nodes: ExportNode[]) => {
  const map = new Map<number, ExportNode[]>();
  for (const node of nodes) {
    if (node.node_number === node.parent_node) continue;
    const list = map.get(node.parent_node) ?? [];
    list.push(node);
    map.set(node.parent_node, list);
  }
  for (const list of map.values()) list.sort((a, b) => a.node_number - b.node_number);
  return map;
};

/** Conditions of a node's children, in order. */
export const branchConditions = (children: ExportNode[]): Condition[] => {
  const missingOnly = (c: ExportNode) => isBlank(c.lower_bound) || isBlank(c.upper_bound);
  const bounded = children.filter(c => !missingOnly(c));
  const first = bounded[0];
  const last = bounded[bounded.length - 1];
  return children.map(child => {
    const variable = String(child.variable);
    const withMissing = Number(child.missing) === 1;
    if (missingOnly(child)) return { kind: 'missing', variable };
    if (Array.isArray(child.list_values)) {
      return { kind: 'in', variable, missing: withMissing,
        values: (child.list_values as unknown[]).map(v => (typeof v === 'number' ? v : String(v))) };
    }
    const lower = Number(child.lower_bound);
    const upper = Number(child.upper_bound);
    if (child === first) return { kind: 'le', variable, value: upper, missing: withMissing };
    if (child === last) return { kind: 'gt', variable, value: lower, missing: withMissing };
    return { kind: 'range', variable, lower, upper, missing: withMissing };
  });
};

/** Column renames are stored original -> renamed ("count" -> "count_"); exported
 *  code must use the original names, which is what production data contains. */
export const withOriginalNames = (nodes: ExportNode[], renames?: Record<string, string>): ExportNode[] => {
  const originalOf = new Map(Object.entries(renames ?? {}).map(([original, renamed]) => [renamed, original]));
  if (originalOf.size === 0) return nodes;
  return nodes.map(node => (originalOf.has(String(node.variable))
    ? { ...node, variable: originalOf.get(String(node.variable)) as string }
    : node));
};

const num = (n: number) => (Number.isFinite(n) ? String(n) : n > 0 ? 'float("inf")' : 'float("-inf")');

// ---------------------------------------------------------------- Python
const pyCol = (variable: string) => `row[${JSON.stringify(variable)}]`;

const pyValue = (v: string | number) => (typeof v === 'number' ? num(v) : JSON.stringify(v));

export const pythonCondition = (c: Condition): string => {
  const x = pyCol(c.variable);
  if (c.kind === 'missing') return `pd.isna(${x})`;
  let base: string;
  if (c.kind === 'in') {
    const values = (c as Extract<Condition, { kind: 'in' }>).values;
    base = values.length ? `${x} in {${values.map(pyValue).join(', ')}}` : 'False';
  } else if (c.kind === 'range') base = `${num(c.lower)} < ${x} <= ${num(c.upper)}`;
  else if (c.kind === 'le') base = `${x} <= ${num(c.value)}`;
  else base = `${x} > ${num(c.value)}`;
  return c.missing ? `(${base}) or pd.isna(${x})` : base;
};

export const generatePythonCode = (treeNodes: ExportNode[], renames?: Record<string, string>): string => {
  if (treeNodes.length === 0) return '';
  const nodes = withOriginalNames(treeNodes, renames);
  const children = childrenOf(nodes);
  const variables = [...new Set(nodes.filter(n => n.variable && n.variable !== 'Parent').map(n => String(n.variable)))];

  const block = (nodeNumber: number, depth: number): string => {
    const indent = '    '.repeat(depth);
    const kids = children.get(nodeNumber) ?? [];
    if (kids.length === 0) return `${indent}return ${nodeNumber}\n`;
    const conditions = branchConditions(kids);
    let out = '';
    kids.forEach((kid, i) => {
      out += `${indent}${i === 0 ? 'if' : 'elif'} ${pythonCondition(conditions[i])}:\n`;
      out += block(kid.node_number, depth + 1);
    });
    // Values not seen when the tree was built stay in this node.
    out += `${indent}return ${nodeNumber}\n`;
    return out;
  };

  return `import pandas as pd


def assign_node_number(row):
    """Return the decision tree node a record ends up in.

    row: a pandas Series (or dict) with the columns
        ${variables.join(', ') || '(none)'}
    Missing values (None / NaN) follow the tree's missing-value branches.
    """
${block(1, 1)}

if __name__ == "__main__":
    data = pd.read_csv("your_data.csv")  # must contain the columns listed above
    data["node_number"] = data.apply(assign_node_number, axis=1)
    print(data["node_number"].value_counts().sort_index())
`;
};

// ---------------------------------------------------------------- SQL
const sqlCol = (variable: string) => `"${variable.replace(/"/g, '""')}"`;
const sqlValue = (v: string | number) => (typeof v === 'number' ? String(v) : `'${v.replace(/'/g, "''")}'`);

export const sqlCondition = (c: Condition): string => {
  const x = sqlCol(c.variable);
  if (c.kind === 'missing') return `${x} IS NULL`;
  let base: string;
  if (c.kind === 'in') {
    const values = (c as Extract<Condition, { kind: 'in' }>).values;
    base = values.length ? `${x} IN (${values.map(sqlValue).join(', ')})` : '1 = 0';
  } else if (c.kind === 'range') base = `${x} > ${c.lower} AND ${x} <= ${c.upper}`;
  else if (c.kind === 'le') base = `${x} <= ${c.value}`;
  else base = `${x} > ${c.value}`;
  return c.missing ? `(${base} OR ${x} IS NULL)` : `(${base})`;
};

export const generateSQLCode = (treeNodes: ExportNode[], renames?: Record<string, string>): string => {
  if (treeNodes.length === 0) return '';
  const nodes = withOriginalNames(treeNodes, renames);
  const children = childrenOf(nodes);
  const variables = [...new Set(nodes.filter(n => n.variable && n.variable !== 'Parent').map(n => String(n.variable)))];

  const expr = (nodeNumber: number, depth: number): string => {
    const kids = children.get(nodeNumber) ?? [];
    if (kids.length === 0) return String(nodeNumber);
    const indent = '  '.repeat(depth);
    const conditions = branchConditions(kids);
    let out = 'CASE\n';
    kids.forEach((kid, i) => {
      out += `${indent}  WHEN ${sqlCondition(conditions[i])} THEN ${expr(kid.node_number, depth + 2)}\n`;
    });
    out += `${indent}  ELSE ${nodeNumber}\n${indent}END`;
    return out;
  };

  return `-- Decision tree scoring: adds node_number to every row.
-- Columns used: ${variables.join(', ') || '(none)'}
-- Replace your_table with your table name. Identifiers are double-quoted
-- (standard SQL); use backticks instead on MySQL / BigQuery.

SELECT
  t.*,
  ${expr(1, 1)} AS node_number
FROM your_table AS t;
`;
};
