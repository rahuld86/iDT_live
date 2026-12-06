import React, { useEffect, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useToast } from "@/hooks/use-toast";
import { apiService, errorMessage } from '@/services/api';
import EditCategoricalBinsDialog from './EditCategoricalBinsDialog';
import NumericBinsEditor, { MissingInfo, MissingTarget, NumericSplitBin } from './NumericBinsEditor';
import { categoricalBinsFromNodes, CategoricalBin } from './categoricalBins';

interface EditSplitDialogProps {
  isOpen: boolean;
  onClose: () => void;
  nodeNumber: number;
  variableName: string;
  nodeMaster: any[];
  onSplit: (variableName: string) => void;
}

interface NumericState {
  bins: NumericSplitBin[];
  missing: MissingTarget;
  missingInfo: MissingInfo;
}

const isBlank = (value: unknown) => value === null || value === undefined || value === '' || Number.isNaN(Number(value));

const EditSplitDialog: React.FC<EditSplitDialogProps> = ({
  isOpen,
  onClose,
  nodeNumber,
  variableName,
  nodeMaster,
  onSplit,
}) => {
  const [isLoading, setIsLoading] = useState(false);
  const [numeric, setNumeric] = useState<NumericState | null>(null);
  const [categoricalBins, setCategoricalBins] = useState<CategoricalBin[] | null>(null);
  const [regressionFlag, setRegressionFlag] = useState<number>(0);
  const { toast } = useToast();

  useEffect(() => {
    if (!isOpen || !nodeNumber || !variableName) return;
    let cancelled = false;
    const load = async () => {
      setIsLoading(true);
      setNumeric(null);
      setCategoricalBins(null);
      try {
        const [info, flag] = await Promise.all([
          apiService.variableInfo(nodeNumber, variableName),
          apiService.getRegressionFlag().catch(() => ({ regression_flag: 0 })),
        ]);
        if (cancelled) return;
        setRegressionFlag(flag?.regression_flag ?? 0);
        const children = nodeMaster.filter(node => node.parent_node === nodeNumber);

        if (info.var_type === 'categorical') {
          setCategoricalBins(categoricalBinsFromNodes(children));
          return;
        }

        // Numerical: use the stored bounds (not the display label, which may be rounded).
        const missingOnly = children.find(node => isBlank(node.lower_bound) || isBlank(node.upper_bound));
        const bounded = children
          .filter(node => node !== missingOnly)
          .map(node => ({
            lower: Number(node.lower_bound),
            upper: Number(node.upper_bound),
            all_records: Number(node.count ?? 0),
            event_rate: Number(node.event_rate ?? 0),
            missing: node.missing === 1 || node.missing === true,
          }))
          .sort((a, b) => a.upper - b.upper);
        const flagged = bounded.findIndex(bin => bin.missing);
        setNumeric({
          bins: bounded.map(({ missing: _m, ...bin }) => bin),
          missing: missingOnly ? 'separate' : flagged >= 0 ? flagged : 0,
          missingInfo: { count: info.missing_count, eventRate: info.missing_event_rate },
        });
      } catch (error) {
        if (!cancelled) {
          toast({ title: 'Error', description: errorMessage(error, 'Failed to load the current split.'), variant: 'destructive' });
        }
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };
    load();
    return () => { cancelled = true; };
  }, [isOpen, nodeNumber, variableName, nodeMaster]);

  const handleApplied = () => {
    onSplit(variableName);
    onClose();
  };

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      {!categoricalBins && (
        <DialogContent className="sm:max-w-[900px] max-h-[85vh] flex flex-col">
          <DialogHeader className="flex-shrink-0">
            <DialogTitle>Edit Split - {variableName}</DialogTitle>
            <DialogDescription>
              Edit the current splits for {variableName} at Node {nodeNumber}. Changing the split replaces the
              node's existing sub-tree.
            </DialogDescription>
          </DialogHeader>
          {isLoading || !numeric ? (
            <div className="flex items-center justify-center h-32 text-sm text-muted-foreground">
              {isLoading ? 'Loading current splits...' : 'No current split found.'}
            </div>
          ) : (
            <NumericBinsEditor
              nodeNumber={nodeNumber}
              variableName={variableName}
              initialBins={numeric.bins}
              initialMissing={numeric.missing}
              missingInfo={numeric.missingInfo}
              regressionFlag={regressionFlag}
              applyLabel="Apply Edit Split"
              successMessage="Split edited successfully!"
              onApplied={handleApplied}
              onCancel={onClose}
            />
          )}
        </DialogContent>
      )}

      <EditCategoricalBinsDialog
        isOpen={!!categoricalBins}
        onClose={onClose}
        bins={categoricalBins || []}
        onSave={handleApplied}
        nodeNumber={nodeNumber}
        variableName={variableName}
      />
    </Dialog>
  );
};

export default EditSplitDialog;
