import React, { useEffect, useRef, useState } from 'react';
import { DialogFooter } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Merge } from 'lucide-react';
import { apiService, errorMessage } from '@/services/api';
import { useToast } from '@/hooks/use-toast';
import {
  NumericBin, formatEventRate, mergeNumericBin, splitNumericBin, updateNumericBound,
} from '@/lib/tree-utils';

export interface NumericSplitBin extends NumericBin {
  all_records: number;
  event_rate: number;
}

/** Where missing values go: into bin ``index`` or into their own node. */
export type MissingTarget = number | 'separate';

export interface MissingInfo {
  count: number;
  eventRate: number;
}

interface NumericBinsEditorProps {
  nodeNumber: number;
  variableName: string;
  initialBins: NumericSplitBin[];
  initialMissing: MissingTarget;
  missingInfo: MissingInfo;
  regressionFlag: number;
  applyLabel: string;
  successMessage: string;
  onApplied: () => void;
  onCancel: () => void;
}

const MAX_BRANCHES = 9;

const NumericBinsEditor: React.FC<NumericBinsEditorProps> = ({
  nodeNumber, variableName, initialBins, initialMissing, missingInfo, regressionFlag,
  applyLabel, successMessage, onApplied, onCancel,
}) => {
  const { toast } = useToast();
  const [bins, setBins] = useState<NumericSplitBin[]>(initialBins);
  const [missing, setMissing] = useState<MissingTarget>(initialMissing);
  const [missingStats, setMissingStats] = useState<MissingInfo>(missingInfo);
  const [cutoff, setCutoff] = useState('');
  const [isEvaluating, setIsEvaluating] = useState(false);
  const [isApplying, setIsApplying] = useState(false);
  const requestId = useRef(0);
  const hasMissing = missingInfo.count > 0;

  useEffect(() => {
    setBins(initialBins);
    setMissing(initialMissing);
    setMissingStats(missingInfo);
  }, [initialBins, initialMissing, missingInfo]);

  const formatRate = (rate: number) => (regressionFlag === 1
    ? Number(rate || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : formatEventRate(rate));

  const splitsForApi = (list: NumericSplitBin[], target: MissingTarget) => {
    const rows: Array<{ lower_bound: number | null; upper_bound: number | null; list_values: string; missing: number }> =
      list.map((bin, i) => ({
        lower_bound: bin.lower,
        upper_bound: bin.upper,
        list_values: `(${bin.lower}, ${bin.upper}]`,
        missing: hasMissing && target === i ? 1 : 0,
      }));
    if (hasMissing && target === 'separate') {
      rows.push({ lower_bound: null, upper_bound: null, list_values: 'Missing', missing: 1 });
    }
    return rows;
  };

  // Re-evaluate statistics; stale responses (from an earlier edit) are ignored.
  const evaluate = async (list: NumericSplitBin[], target: MissingTarget) => {
    if (list.length === 0) return;
    const id = ++requestId.current;
    setIsEvaluating(true);
    try {
      const response = await apiService.evalSplit(nodeNumber, variableName, splitsForApi(list, target));
      if (id !== requestId.current) return;
      const rows = response.eval_split;
      setBins(list.map((bin, i) => ({
        ...bin,
        all_records: Number(rows[i]?.all_records ?? 0),
        event_rate: Number(rows[i]?.event_rate ?? 0),
      })));
      if (target === 'separate' && rows[list.length]) {
        setMissingStats({ count: Number(rows[list.length].all_records), eventRate: Number(rows[list.length].event_rate) });
      }
    } catch (error) {
      toast({ title: 'Error', description: errorMessage(error, 'Failed to evaluate splits.'), variant: 'destructive' });
    } finally {
      if (id === requestId.current) setIsEvaluating(false);
    }
  };

  // Keep the missing assignment pointing at a valid bin after bins change.
  const clampMissing = (target: MissingTarget, length: number): MissingTarget =>
    target === 'separate' ? target : Math.min(Math.max(target, 0), Math.max(length - 1, 0));

  const commit = (next: NumericSplitBin[], target: MissingTarget = missing) => {
    const clamped = clampMissing(target, next.length);
    setBins(next);
    setMissing(clamped);
    evaluate(next, clamped);
  };

  const handleBoundBlur = (index: number, field: 'lower' | 'upper', raw: string) => {
    const value = parseFloat(raw);
    if (Number.isNaN(value) || value === bins[index][field]) return;
    commit(updateNumericBound(bins, index, field, value));
  };

  const handleAddBin = () => {
    const value = parseFloat(cutoff);
    const next = splitNumericBin(bins, value);
    if (!next) {
      toast({
        title: 'Invalid Cutoff',
        description: 'The cutoff must lie strictly inside an existing bin.',
        variant: 'destructive',
      });
      return;
    }
    setCutoff('');
    const insertedAt = bins.findIndex(bin => value > bin.lower && value < bin.upper);
    commit(next, typeof missing === 'number' && missing > insertedAt ? missing + 1 : missing);
  };

  const handleMerge = (index: number) => {
    const left = index === bins.length - 1 ? index - 1 : index;
    let target = missing;
    if (typeof target === 'number' && target > left) target -= 1;
    commit(mergeNumericBin(bins, index), target);
  };

  const handleMissingChange = (target: MissingTarget) => {
    setMissing(target);
    evaluate(bins, target);
  };

  const branchCount = bins.length + (hasMissing && missing === 'separate' ? 1 : 0);
  const branchError = branchCount > MAX_BRANCHES
    ? `A node can have at most ${MAX_BRANCHES} branches (currently ${branchCount}). Merge some bins.`
    : branchCount < 2 ? 'A split needs at least two branches.' : null;

  const handleApply = async () => {
    if (branchError) return;
    setIsApplying(true);
    try {
      await apiService.delSubTree(nodeNumber);
      const response = await apiService.addNode(nodeNumber, variableName, splitsForApi(bins, missing));
      if (!response.success) throw new Error(response.message || 'Failed to apply the split.');
      toast({ title: 'Success', description: successMessage });
      onApplied();
    } catch (error) {
      toast({ title: 'Error', description: errorMessage(error, 'Failed to apply the split.'), variant: 'destructive' });
    } finally {
      setIsApplying(false);
    }
  };

  const missingShare = missingInfo.count > 0 && bins.length > 0
    ? ` (${missingInfo.count.toLocaleString()} records)` : '';

  return (
    <>
      <div className="flex-shrink-0 flex items-end gap-3 p-3 bg-muted/30 rounded-lg border">
        <div className="flex-1">
          <Label htmlFor="new-bin-cutoff" className="text-sm font-medium">Add New Bin</Label>
          <Input
            id="new-bin-cutoff"
            type="number"
            step="any"
            placeholder="Enter cutoff value"
            value={cutoff}
            onChange={(e) => setCutoff(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && cutoff) handleAddBin(); }}
            className="mt-1 h-8"
          />
        </div>
        <Button onClick={handleAddBin} disabled={!cutoff || isEvaluating} className="h-8 px-3" size="sm">
          Add Bin
        </Button>
      </div>

      <p className="flex-shrink-0 text-xs text-muted-foreground">
        Bins are (lower, upper]. The first bin also takes everything below its upper bound and the
        last bin everything above its lower bound.
      </p>

      <div className="flex-1 overflow-hidden min-h-0">
        <div className="h-full max-h-[320px] overflow-y-auto border rounded-lg">
          <div className="sticky top-0 bg-background border-b z-10">
            <div className="grid grid-cols-12 gap-2 px-3 py-2 text-xs font-medium text-muted-foreground bg-muted/50">
              <div className="col-span-1 text-center">#</div>
              <div className="col-span-3">Lower Bound</div>
              <div className="col-span-3">Upper Bound</div>
              <div className="col-span-2 text-right">Records</div>
              <div className="col-span-1 text-right">{regressionFlag === 1 ? 'Average' : 'Event Rate'}</div>
              <div className="col-span-1 text-center">{hasMissing ? 'Missing' : ''}</div>
              <div className="col-span-1 text-center">Merge</div>
            </div>
          </div>
          <div className="divide-y">
            {bins.map((bin, index) => (
              <div key={`${index}-${bin.lower}-${bin.upper}`} className="grid grid-cols-12 gap-2 px-3 py-2 hover:bg-accent/30">
                <div className="col-span-1 flex items-center justify-center">
                  <Badge variant="outline" className="text-xs w-6 h-6 flex items-center justify-center p-0">{index + 1}</Badge>
                </div>
                <div className="col-span-3">
                  <Input
                    type="number" step="any" defaultValue={bin.lower} className="h-7 text-xs"
                    disabled={index === 0}
                    title={index === 0 ? 'The first bin is open below' : undefined}
                    onBlur={(e) => handleBoundBlur(index, 'lower', e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                  />
                </div>
                <div className="col-span-3">
                  <Input
                    type="number" step="any" defaultValue={bin.upper} className="h-7 text-xs"
                    disabled={index === bins.length - 1}
                    title={index === bins.length - 1 ? 'The last bin is open above' : undefined}
                    onBlur={(e) => handleBoundBlur(index, 'upper', e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                  />
                </div>
                <div className="col-span-2 flex items-center justify-end">
                  {isEvaluating ? <div className="animate-pulse bg-muted h-5 w-12 rounded" /> : (
                    <span className="text-xs font-mono">{Number(bin.all_records || 0).toLocaleString()}</span>
                  )}
                </div>
                <div className="col-span-1 flex items-center justify-end">
                  {isEvaluating ? <div className="animate-pulse bg-muted h-5 w-10 rounded" /> : (
                    <span className="text-xs font-mono">{formatRate(bin.event_rate)}</span>
                  )}
                </div>
                <div className="col-span-1 flex items-center justify-center">
                  {hasMissing && (
                    <input
                      type="radio" name="missing-bin" className="w-3 h-3"
                      aria-label={`Put missing values in bin ${index + 1}`}
                      checked={missing === index}
                      onChange={() => handleMissingChange(index)}
                    />
                  )}
                </div>
                <div className="col-span-1 flex items-center justify-center">
                  <Button
                    variant="ghost" size="sm" className="h-6 w-6 p-0"
                    disabled={bins.length < 2 || isEvaluating}
                    title={index === bins.length - 1 ? 'Merge with the previous bin' : 'Merge with the next bin'}
                    onClick={() => handleMerge(index)}
                  >
                    <Merge className="h-3 w-3" />
                  </Button>
                </div>
              </div>
            ))}

            {hasMissing && (
              <div className={`grid grid-cols-12 gap-2 px-3 py-2 ${missing === 'separate' ? 'bg-amber-50' : 'bg-muted/20'}`}>
                <div className="col-span-1 flex items-center justify-center">
                  <Badge variant="outline" className="text-[10px] h-6 px-1">NA</Badge>
                </div>
                <div className="col-span-6 flex items-center text-xs font-medium">
                  Missing values as a separate node{missingShare}
                </div>
                <div className="col-span-2 flex items-center justify-end">
                  {missing === 'separate' && (isEvaluating
                    ? <div className="animate-pulse bg-muted h-5 w-12 rounded" />
                    : <span className="text-xs font-mono">{missingStats.count.toLocaleString()}</span>)}
                </div>
                <div className="col-span-1 flex items-center justify-end">
                  {missing === 'separate' && !isEvaluating && (
                    <span className="text-xs font-mono">{formatRate(missingStats.eventRate)}</span>
                  )}
                </div>
                <div className="col-span-1 flex items-center justify-center">
                  <input
                    type="radio" name="missing-bin" className="w-3 h-3"
                    aria-label="Keep missing values as a separate node"
                    checked={missing === 'separate'}
                    onChange={() => handleMissingChange('separate')}
                  />
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {!hasMissing && (
        <p className="flex-shrink-0 text-xs text-muted-foreground">This node has no missing values for {variableName}.</p>
      )}
      {branchError && <p className="flex-shrink-0 text-xs font-medium text-destructive">{branchError}</p>}

      <DialogFooter className="flex-shrink-0">
        <Button variant="outline" onClick={onCancel}>Cancel</Button>
        <Button onClick={handleApply} disabled={isApplying || isEvaluating || !!branchError || bins.length === 0}>
          {isApplying ? 'Applying...' : applyLabel}
        </Button>
      </DialogFooter>
    </>
  );
};

export default NumericBinsEditor;
