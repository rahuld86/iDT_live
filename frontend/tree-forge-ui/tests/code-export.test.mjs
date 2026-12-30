import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import ts from 'typescript';

const source = readFileSync(new URL('../src/lib/code-export.ts', import.meta.url), 'utf8');
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext },
}).outputText;
const { generatePythonCode, generateSQLCode, branchConditions, pythonCondition, sqlCondition, withOriginalNames } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`
);

const tree = [
  { node_number: 1, parent_node: 0, variable: 'Parent', lower_bound: 'Parent', upper_bound: 'Parent', list_values: 'Parent', missing: 0 },
  { node_number: 2, parent_node: 1, variable: 'Age', lower_bound: -1, upper_bound: 30, list_values: '(-1, 30]', missing: 0 },
  { node_number: 3, parent_node: 1, variable: 'Age', lower_bound: 30, upper_bound: 50, list_values: '(30, 50]', missing: 0 },
  { node_number: 4, parent_node: 1, variable: 'Age', lower_bound: 50, upper_bound: 99, list_values: '(50, 99]', missing: 0 },
  { node_number: 5, parent_node: 1, variable: 'Age', lower_bound: null, upper_bound: null, list_values: 'Missing', missing: 1 },
  { node_number: 6, parent_node: 2, variable: 'my city', lower_bound: 0, upper_bound: 1, list_values: ["O'Brien", 'Pune'], missing: 1 },
  { node_number: 7, parent_node: 2, variable: 'my city', lower_bound: 1, upper_bound: 2, list_values: ['Delhi'], missing: 0 },
];

test('numeric branches follow first / middle / last / missing semantics', () => {
  const conds = branchConditions(tree.filter(n => n.parent_node === 1));
  assert.deepEqual(conds.map(c => c.kind), ['le', 'range', 'gt', 'missing']);
  assert.equal(pythonCondition(conds[0]), 'row["Age"] <= 30');
  assert.equal(pythonCondition(conds[1]), '30 < row["Age"] <= 50');
  assert.equal(pythonCondition(conds[2]), 'row["Age"] > 50');
  assert.equal(pythonCondition(conds[3]), 'pd.isna(row["Age"])');
});

test('python code has no empty blocks, keeps case, quotes names and values safely', () => {
  const code = generatePythonCode(tree);
  assert.match(code, /if \(row\["my city"\] in \{"O'Brien", "Pune"\}\) or pd\.isna\(row\["my city"\]\):\n\s+return 6/);
  assert.doesNotMatch(code, /Glucose|BMI|np\.nan/);
  // every "if/elif ...:" line is followed by a more-indented line
  const lines = code.split('\n');
  lines.forEach((line, i) => {
    if (/^\s*(if|elif) .*:$/.test(line)) {
      const indent = line.match(/^\s*/)[0].length;
      assert.ok(lines[i + 1].match(/^\s*/)[0].length > indent, `empty block after: ${line}`);
    }
  });
});

test('unsplit internal node returns its own number', () => {
  const code = generatePythonCode(tree.filter(n => n.node_number !== 6 && n.node_number !== 7));
  assert.match(code, /if row\["Age"\] <= 30:\n\s+return 2/);
});

test('SQL uses nested CASE ... END and SQL quoting', () => {
  const sql = generateSQLCode(tree);
  assert.match(sql, /WHEN \("Age" <= 30\) THEN CASE/);
  assert.match(sql, /\("my city" IN \('O''Brien', 'Pune'\) OR "my city" IS NULL\)/);
  assert.equal((sql.match(/CASE/g) || []).length, (sql.match(/\bEND\b/g) || []).length);
  assert.equal((sql.match(/SELECT/g) || []).length, 1);
  assert.equal(sqlCondition({ kind: 'range', variable: 'a"b', lower: 1, upper: 2, missing: false }), '("a""b" > 1 AND "a""b" <= 2)');
});

test('exported code uses original names for columns renamed on import', () => {
  const nodes = [
    { node_number: 1, parent_node: 0, variable: 'Parent', lower_bound: 'Parent', upper_bound: 'Parent', list_values: 'Parent', missing: 0 },
    { node_number: 2, parent_node: 1, variable: 'count_', lower_bound: -1, upper_bound: 5, list_values: '(-1, 5]', missing: 0 },
    { node_number: 3, parent_node: 1, variable: 'count_', lower_bound: 5, upper_bound: 9, list_values: '(5, 9]', missing: 0 },
  ];
  const renames = { count: 'count_' };
  const python = generatePythonCode(nodes, renames);
  const sql = generateSQLCode(nodes, renames);
  assert.ok(python.includes('row["count"] <= 5') && !python.includes('count_'));
  assert.ok(sql.includes('"count" <= 5') && !sql.includes('count_'));
  assert.equal(withOriginalNames(nodes, {}), nodes);
  assert.equal(nodes[1].variable, 'count_'); // input not mutated
});
