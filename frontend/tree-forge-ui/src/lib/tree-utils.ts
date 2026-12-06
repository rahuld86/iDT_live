/** Index children once while preserving their original order and object identity. */
export const indexChildren = <T extends { parent_node: number }>(nodes: readonly T[]) => {
  const childrenByParent = new Map<number, T[]>();
  for (const node of nodes) {
    // Match the strict equality used by the original filter (NaN never matches).
    if (Number.isNaN(node.parent_node)) continue;
    const children = childrenByParent.get(node.parent_node);
    if (children) children.push(node);
    else childrenByParent.set(node.parent_node, [node]);
  }
  return childrenByParent;
};

/** Estimate SVG text widths without browser measurement, including Unicode. */
export const truncateText = (text: string, maxWidth: number, fontSize: number) => {
  const characters = Array.from(text);
  const widthOfCharacter = (char: string) => fontSize * (
    char.charCodeAt(0) > 0xff ? 1 : /[MW@%]/.test(char) ? 0.9 : /[il.,' :]/.test(char) ? 0.3 : 0.65
  );
  // Each prefix is measured once; repeatedly trimming and remeasuring is quadratic.
  const widths = [0];
  for (const char of characters) widths.push(widths[widths.length - 1] + widthOfCharacter(char));
  if (widths[characters.length] <= maxWidth) return text;

  const ellipsisWidth = widthOfCharacter('…');
  let length = characters.length;
  while (length && widths[length] + ellipsisWidth > maxWidth) length--;
  return characters.slice(0, length).join('') + '…';
};

/**
 * Format a continuous-variable bound without hiding meaningful small values.
 * Values below one retain the first significant decimal and one decimal after it.
 */
export const formatContinuousBound = (value: unknown): string | null => {
  if (value === null || value === undefined || value === '') return null;

  const numericValue = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(numericValue)) return null;

  const absoluteValue = Math.abs(numericValue);
  if (absoluteValue === 0) return '0.00';
  if (absoluteValue > 10) return numericValue.toFixed(0);
  if (absoluteValue >= 1) return numericValue.toFixed(1);

  const decimalPlaces = Math.min(
    100,
    Math.max(2, 1 - Math.floor(Math.log10(absoluteValue))),
  );
  return numericValue.toFixed(decimalPlaces);
};

/** Return an interval label only when both continuous bounds are usable. */
export const formatContinuousRange = (lowerBound: unknown, upperBound: unknown): string | null => {
  const lower = formatContinuousBound(lowerBound);
  const upper = formatContinuousBound(upperBound);
  return lower !== null && upper !== null ? `[${lower}, ${upper}]` : null;
};

/** Classification event rate as a percentage with two decimals, e.g. "12.35%". */
export const formatEventRate = (rate: unknown): string => {
  const value = typeof rate === 'number' ? rate : Number(rate);
  return Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : '—';
};

type RuleNode = { node_number: number; parent_node: number; node_rule?: string | null };

const wrapRule = (rule: string) => (/ \| | and | or /i.test(rule) ? `(${rule})` : rule);

/**
 * Full path rule for every node: the rules of all ancestors (excluding the root)
 * joined with AND, e.g. node 5 -> "age > 45 AND income > 10000".
 */
export const buildFullRules = <T extends RuleNode>(nodes: readonly T[]): Map<number, string> => {
  const byNumber = new Map<number, T>();
  for (const node of nodes) byNumber.set(node.node_number, node);
  const cache = new Map<number, string[]>();

  const pathOf = (nodeNumber: number, seen: Set<number>): string[] => {
    const cached = cache.get(nodeNumber);
    if (cached) return cached;
    const node = byNumber.get(nodeNumber);
    if (!node || seen.has(nodeNumber)) return [];
    seen.add(nodeNumber);
    const rule = (node.node_rule ?? '').trim();
    const own = rule && rule !== 'Parent' ? [wrapRule(rule)] : [];
    const path = [...pathOf(node.parent_node, seen), ...own];
    cache.set(nodeNumber, path);
    return path;
  };

  const result = new Map<number, string>();
  for (const node of nodes) result.set(node.node_number, pathOf(node.node_number, new Set()).join(' AND '));
  return result;
};

/** A numerical bin: (lower, upper]. The first bin is open below, the last open above. */
export interface NumericBin {
  lower: number;
  upper: number;
}

/** Re-chain bins so each starts where the previous ends and drop empty ranges. */
export const normalizeNumericBins = <T extends NumericBin>(bins: readonly T[]): T[] => {
  const sorted = [...bins].sort((a, b) => a.upper - b.upper);
  const result: T[] = [];
  for (const bin of sorted) {
    const previous = result[result.length - 1];
    const lower = previous ? previous.upper : bin.lower;
    if (bin.upper > lower) result.push({ ...bin, lower });
  }
  return result;
};

/**
 * Move one bound. Changing an upper bound moves the next bin's lower bound (bins it
 * swallows are removed); changing a lower bound moves the previous bin's upper bound.
 */
export const updateNumericBound = <T extends NumericBin>(
  bins: readonly T[], index: number, field: 'lower' | 'upper', value: number,
): T[] => {
  if (!Number.isFinite(value) || index < 0 || index >= bins.length) return [...bins];
  if (field === 'upper') {
    const kept = bins.filter((bin, i) => i <= index || bin.upper > value);
    const updated = kept.map((bin, i) => (i === index ? { ...bin, upper: value } : bin));
    if (updated[index + 1]) updated[index + 1] = { ...updated[index + 1], lower: value };
    return normalizeNumericBins(updated.filter((bin, i) => i <= index || bin.upper > value));
  }
  if (index === 0) {
    return bins.map((bin, i) => (i === 0 ? { ...bin, lower: Math.min(value, bin.upper - 1e-9) } : bin));
  }
  const kept = bins.filter((bin, i) => i >= index || bin.lower < value);
  const position = kept.indexOf(bins[index]);
  const updated = kept.map((bin, i) => (i === position ? { ...bin, lower: value } : bin));
  if (position > 0) updated[position - 1] = { ...updated[position - 1], upper: value };
  return normalizeNumericBins(updated);
};

/** Split the bin containing ``cutoff`` into two; null when no bin strictly contains it. */
export const splitNumericBin = <T extends NumericBin>(bins: readonly T[], cutoff: number): T[] | null => {
  const index = bins.findIndex(bin => cutoff > bin.lower && cutoff < bin.upper);
  if (!Number.isFinite(cutoff) || index < 0) return null;
  const target = bins[index];
  return [...bins.slice(0, index), { ...target, upper: cutoff }, { ...target, lower: cutoff }, ...bins.slice(index + 1)];
};

/** Merge bin ``index`` with its right neighbour (or left neighbour for the last bin). */
export const mergeNumericBin = <T extends NumericBin>(bins: readonly T[], index: number): T[] => {
  if (bins.length < 2 || index < 0 || index >= bins.length) return [...bins];
  const left = index === bins.length - 1 ? index - 1 : index;
  const merged = { ...bins[left], upper: bins[left + 1].upper };
  return [...bins.slice(0, left), merged, ...bins.slice(left + 2)];
};
