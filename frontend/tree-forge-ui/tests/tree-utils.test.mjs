import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import ts from 'typescript';

// Use the project's existing compiler so tests need no browser or extra runner.
const source = readFileSync(new URL('../src/lib/tree-utils.ts', import.meta.url), 'utf8');
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext },
}).outputText;
const { buildFullRules, mergeNumericBin, normalizeNumericBins, splitNumericBin, updateNumericBound, formatContinuousBound, formatContinuousRange, formatEventRate, indexChildren, truncateText } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`
);

test('child lookup preserves sibling order, duplicates, and original objects', () => {
  const nodes = [
    { node_number: 3, parent_node: 1 },
    { node_number: 1, parent_node: 0 },
    { node_number: 2, parent_node: 1 },
    { node_number: 2, parent_node: 1 },
    { node_number: 4, parent_node: 2 },
  ];
  const original = structuredClone(nodes);
  const index = indexChildren(nodes);
  assert.deepEqual(index.get(1), [nodes[0], nodes[2], nodes[3]]);
  assert.equal(index.get(2)[0], nodes[4]);
  assert.equal(index.has(4), false);
  assert.deepEqual(nodes, original);
  assert.equal(index.get(1)[0], nodes[0]);
});

test('empty input and strict parent matching behave like the original lookup', () => {
  assert.equal(indexChildren([]).size, 0);
  const nodes = [{ parent_node: 1 }, { parent_node: '1' }, { parent_node: NaN }];
  const index = indexChildren(nodes);
  for (const parent of [1, '1', NaN, 0, undefined]) {
    assert.deepEqual(index.get(parent) || [], nodes.filter(node => node.parent_node === parent));
  }
});

test('short labels and text exactly at the width limit remain unchanged', () => {
  assert.equal(truncateText('approve', 84, 11), 'approve');
  assert.equal(truncateText('Node 7', 80, 12), 'Node 7');
  assert.equal(truncateText('WW', 21.6, 12), 'WW');
  assert.equal(truncateText('', 80, 12), '');
});

test('long labels reserve space for the ellipsis', () => {
  assert.equal(truncateText('W'.repeat(10000), 80, 12), 'WWWWWW…');
  assert.equal(truncateText('approve', 0, 12), '…');
});

test('Unicode truncation preserves complete code points', () => {
  assert.equal(truncateText('审批😀', 24, 12), '审…');
  assert.equal(truncateText('😀😀😀', 24, 12), '😀…');
});

test('continuous bounds show the exact cut point', () => {
  assert.equal(formatContinuousBound(11), '11');
  assert.equal(formatContinuousBound(45.5), '45.5');
  assert.equal(formatContinuousBound(10.4), '10.4');
  assert.equal(formatContinuousBound(8.7324), '8.7324');
  assert.equal(formatContinuousBound(0.0304633), '0.0304633');
  assert.equal(formatContinuousBound(-0.001), '-0.001');
  assert.equal(formatContinuousBound(0.1 + 0.2), '0.3');
  assert.equal(formatContinuousBound(164581), '164581');
  assert.equal(formatContinuousBound(1.39e-9), '1.39e-9');
  assert.equal(formatContinuousBound(2e21), '2e+21');
  assert.equal(formatContinuousBound(0), '0');
  assert.equal(formatContinuousBound('12.5'), '12.5');
  assert.equal(formatContinuousBound('Parent'), null);
});

test('continuous range requires both numeric bounds', () => {
  assert.equal(formatContinuousRange(0.0304633, 8.7324), '[0.0304633, 8.7324]');
  assert.equal(formatContinuousRange(null, 8.7324), null);
});

test('full rules chain ancestor rules with AND and wrap compound rules', () => {
  const nodes = [
    { node_number: 1, parent_node: 0, node_rule: 'Parent' },
    { node_number: 2, parent_node: 1, node_rule: 'age > 45' },
    { node_number: 3, parent_node: 1, node_rule: '(age <= 45) | (age == np.nan)' },
    { node_number: 4, parent_node: 2, node_rule: 'income > 10000' },
    { node_number: 5, parent_node: 4, node_rule: "city in ['Pune']" },
    { node_number: 6, parent_node: 3, node_rule: 'x > 1 and x <= 5' },
  ];
  const rules = buildFullRules(nodes);
  assert.equal(rules.get(1), '');
  assert.equal(rules.get(2), 'age > 45');
  assert.equal(rules.get(4), 'age > 45 AND income > 10000');
  assert.equal(rules.get(5), "age > 45 AND income > 10000 AND city in ['Pune']");
  assert.equal(rules.get(6), '((age <= 45) | (age == np.nan)) AND (x > 1 and x <= 5)');
});

test('full rules survive cycles and missing parents', () => {
  const rules = buildFullRules([
    { node_number: 7, parent_node: 8, node_rule: 'a > 1' },
    { node_number: 8, parent_node: 7, node_rule: 'b > 2' },
    { node_number: 9, parent_node: 99, node_rule: 'c > 3' },
  ]);
  assert.equal(rules.get(9), 'c > 3');
  assert.ok(rules.get(7).includes('a > 1'));
});

test('event rate shows two decimals', () => {
  assert.equal(formatEventRate(0.123456), '12.35%');
  assert.equal(formatEventRate(0), '0.00%');
  assert.equal(formatEventRate(null), '0.00%');
  assert.equal(formatEventRate('abc'), '—');
});

const bins = (...edges) => edges.slice(0, -1).map((lower, i) => ({ lower, upper: edges[i + 1] }));
const edges = list => [list[0].lower, ...list.map(b => b.upper)];

test('numeric bins: moving an upper bound swallows bins and keeps contiguity', () => {
  assert.deepEqual(edges(updateNumericBound(bins(0, 10, 20, 30, 40), 0, 'upper', 25)), [0, 25, 30, 40]);
  assert.deepEqual(edges(updateNumericBound(bins(0, 10, 20, 30), 1, 'upper', 15)), [0, 10, 15, 30]);
});

test('numeric bins: moving a lower bound adjusts the previous bin', () => {
  assert.deepEqual(edges(updateNumericBound(bins(0, 10, 20, 30, 40), 3, 'lower', 15)), [0, 10, 15, 40]);
  assert.deepEqual(edges(updateNumericBound(bins(0, 10, 20), 1, 'lower', 12)), [0, 12, 20]);
});

test('numeric bins: split, merge and normalize', () => {
  assert.deepEqual(edges(splitNumericBin(bins(0, 10, 20), 5)), [0, 5, 10, 20]);
  assert.equal(splitNumericBin(bins(0, 10, 20), 10), null);
  assert.deepEqual(edges(mergeNumericBin(bins(0, 10, 20, 30), 1)), [0, 10, 30]);
  assert.deepEqual(edges(mergeNumericBin(bins(0, 10, 20, 30), 2)), [0, 10, 30]);
  assert.deepEqual(edges(normalizeNumericBins([{ lower: 5, upper: 20 }, { lower: -1, upper: 10 }, { lower: 8, upper: 9 }])), [8, 9, 10, 20]);
});
