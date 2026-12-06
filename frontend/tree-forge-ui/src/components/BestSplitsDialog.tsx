import React, { useEffect, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { apiService, errorMessage } from '@/services/api';
import { useToast } from '@/hooks/use-toast';
import NumericBinsEditor, { MissingInfo, MissingTarget, NumericSplitBin } from './NumericBinsEditor';

interface BestSplitsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  nodeNumber: number;
  variableName: string;
  onSplit: (selectedVariable: string) => void;
}

interface EditorState {
  bins: NumericSplitBin[];
  missing: MissingTarget;
  missingInfo: MissingInfo;
}

const BestSplitsDialog: React.FC<BestSplitsDialogProps> = ({
  isOpen,
  onClose,
  nodeNumber,
  variableName,
  onSplit,
}) => {
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [regressionFlag, setRegressionFlag] = useState<number>(0);
  const { toast } = useToast();

  useEffect(() => {
    if (!(isOpen && nodeNumber && variableName)) return;
    let cancelled = false;
    const load = async () => {
      setIsLoading(true);
      setEditor(null);
      try {
        const [response, flag] = await Promise.all([
          apiService.bestSplit(nodeNumber, variableName),
          apiService.getRegressionFlag().catch(() => ({ regression_flag: 0 })),
        ]);
        if (cancelled) return;
        setRegressionFlag(flag?.regression_flag ?? 0);

        // Bounded rows are bins; a row without bounds is the separate missing node.
        const rows = response.best_split;
        const bounded = rows.filter(row => row.lower_bound !== null && row.upper_bound !== null);
        const missingOnly = rows.find(row => row.lower_bound === null || row.upper_bound === null);
        const bins: NumericSplitBin[] = bounded
          .map(row => ({
            lower: Number(row.lower_bound),
            upper: Number(row.upper_bound),
            all_records: Number(row.all_records),
            event_rate: Number(row.event_rate),
            missing: Boolean(row.missing),
          }))
          .sort((a, b) => a.upper - b.upper)
          .map(({ missing: _m, ...bin }) => bin);
        const flagged = bounded
          .slice()
          .sort((a, b) => Number(a.upper_bound) - Number(b.upper_bound))
          .findIndex(row => Boolean(row.missing));
        const missingInfo = {
          count: Number(response.missing_count ?? missingOnly?.all_records ?? 0),
          eventRate: Number(response.missing_event_rate ?? missingOnly?.event_rate ?? 0),
        };
        setEditor({
          bins,
          missing: missingOnly ? 'separate' : flagged >= 0 ? flagged : 0,
          missingInfo,
        });
      } catch (error) {
        if (!cancelled) {
          toast({ title: 'Error', description: errorMessage(error, 'Failed to fetch best splits.'), variant: 'destructive' });
        }
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };
    load();
    return () => { cancelled = true; };
  }, [isOpen, nodeNumber, variableName]);

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className="sm:max-w-[900px] max-h-[85vh] flex flex-col">
        <DialogHeader className="flex-shrink-0">
          <DialogTitle>Best Splits - {variableName}</DialogTitle>
          <DialogDescription>
            Review and modify the best splits for {variableName} at Node {nodeNumber}. Edit bounds, add or merge
            bins, and choose where missing values go before applying the split.
          </DialogDescription>
        </DialogHeader>

        {isLoading || !editor ? (
          <div className="flex items-center justify-center py-8">
            {isLoading ? (
              <>
                <div className="animate-spin rounded-full h-6 w-6 border-b-2 border-primary"></div>
                <span className="ml-2 text-muted-foreground">Loading best splits...</span>
              </>
            ) : (
              <span className="text-muted-foreground">No best splits available.</span>
            )}
          </div>
        ) : (
          <NumericBinsEditor
            nodeNumber={nodeNumber}
            variableName={variableName}
            initialBins={editor.bins}
            initialMissing={editor.missing}
            missingInfo={editor.missingInfo}
            regressionFlag={regressionFlag}
            applyLabel="Apply Force Split"
            successMessage="Force split applied successfully!"
            onApplied={() => { onSplit(variableName); onClose(); }}
            onCancel={onClose}
          />
        )}
      </DialogContent>
    </Dialog>
  );
};

export default BestSplitsDialog;
