/** Shared helpers for categorical bins (force split + edit split dialogs). */

export const MISSING_VALUE = 'Missing';

export interface CategoricalBin {
  bin_number: number;
  values: string[];
  events: number;
  event_rate: number;
  all_records: number;
  hasMissing?: boolean;
}

const toValues = (listValues: unknown): string[] => {
  if (Array.isArray(listValues)) return listValues.map(v => String(v));
  if (typeof listValues === 'string' && listValues.trim() !== '') {
    return listValues.split(',').map(v => v.trim()).filter(Boolean);
  }
  return [];
};

/** Bin values with "Missing" appended once when the bin also holds missing values. */
export const binValues = (listValues: unknown, missing: unknown): string[] => {
  const values = toValues(listValues).filter(v => v !== MISSING_VALUE);
  if (missing === 1 || missing === true) values.push(MISSING_VALUE);
  return values;
};

export const categoricalBinsFromNodes = (nodes: any[]): CategoricalBin[] =>
  nodes.map((node, index) => ({
    bin_number: index + 1,
    values: binValues(node.list_values, node.missing),
    events: Number(node.events ?? 0),
    event_rate: Number(node.event_rate ?? 0),
    all_records: Number(node.count ?? node.all_records ?? 0),
    hasMissing: node.missing === 1 || node.missing === true,
  }));

/** True when the bin holds only missing values, i.e. it is the separate missing node. */
export const isMissingOnlyBin = (bin: CategoricalBin) =>
  bin.values.length === 1 && bin.values[0] === MISSING_VALUE;

/**
 * API rows for categorical bins. A bin that holds only "Missing" is sent without
 * bounds so the backend creates a separate missing-value node.
 */
export const categoricalSplitsForApi = (bins: CategoricalBin[]) =>
  bins.map((bin, index) => {
    if (isMissingOnlyBin(bin)) {
      return { lower_bound: null, upper_bound: null, list_values: [] as string[], missing: 1 };
    }
    return {
      lower_bound: index,
      upper_bound: index + 1,
      list_values: bin.values.filter(v => v !== MISSING_VALUE),
      missing: bin.values.includes(MISSING_VALUE) ? 1 : 0,
    };
  });

/** Move "Missing" into its own bin (separate = true) or back into the first bin. */
export const setMissingSeparate = (bins: CategoricalBin[], separate: boolean): CategoricalBin[] => {
  const stripped = bins
    .map(bin => ({ ...bin, values: bin.values.filter(v => v !== MISSING_VALUE) }))
    .filter(bin => bin.values.length > 0);
  if (separate) {
    stripped.push({ bin_number: 0, values: [MISSING_VALUE], events: 0, event_rate: 0, all_records: 0 });
  } else if (stripped.length > 0) {
    stripped[0] = { ...stripped[0], values: [...stripped[0].values, MISSING_VALUE] };
  }
  return stripped.map((bin, index) => ({ ...bin, bin_number: index + 1 }));
};
