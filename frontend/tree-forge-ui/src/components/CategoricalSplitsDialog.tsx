import React, { useState, useEffect } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { apiService, errorMessage } from '@/services/api';
import { formatEventRate } from '@/lib/tree-utils';
import {
  MISSING_VALUE, binValues, categoricalSplitsForApi, isMissingOnlyBin, setMissingSeparate,
} from './categoricalBins';

const MAX_BRANCHES = 9;
import { useToast } from '@/hooks/use-toast';
import EditCategoricalBinsDialog from './EditCategoricalBinsDialog';

interface CategoricalSplitData {
  all_records: number;
  event_rate: number;
  events: number;
  list_values: string[] | string;
  lower_bound: number | null;
  missing: boolean;
  upper_bound: number | null;
  variable: string;
}

interface CategoricalBinData {
  bin_number: number;
  values: string[];
  events: number;
  event_rate: number;
  all_records: number;
  hasMissing?: boolean;
}

interface CategoricalSplitsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  nodeNumber: number;
  variableName: string;
  onSplit: (selectedVariable: string) => void;
}

const CategoricalSplitsDialog: React.FC<CategoricalSplitsDialogProps> = ({
  isOpen,
  onClose,
  nodeNumber,
  variableName,
  onSplit,
}) => {
  const [categoricalBins, setCategoricalBins] = useState<CategoricalBinData[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [isEvaluating, setIsEvaluating] = useState(false);
  const [editBinsDialog, setEditBinsDialog] = useState<{
    isOpen: boolean;
    binIndex: number;
  }>({
    isOpen: false,
    binIndex: 0
  });
  const { toast } = useToast();
  const [regressionFlag, setRegressionFlag] = useState<number>(0);

  // Fetch best splits when dialog opens
  useEffect(() => {
    if (isOpen && nodeNumber && variableName) {
      fetchCategoricalSplits();
      // Load regression flag for label/formatting switches
      apiService.getRegressionFlag()
        .then((res) => setRegressionFlag(res?.regression_flag ?? 0))
        .catch(() => setRegressionFlag(0));
    }
  }, [isOpen, nodeNumber, variableName]);

  const fetchCategoricalSplits = async () => {
    try {
      setIsLoading(true);
      const response = await apiService.bestSplit(nodeNumber, variableName);
      
      // Transform the response into categorical bin format
      const bins: CategoricalBinData[] = response.best_split.map((split: CategoricalSplitData, index: number) => {
        // "Missing" appears once, also for the separate missing-only row.
        return {
          bin_number: index + 1,
          values: binValues(split.list_values, split.missing ? 1 : 0),
          events: Number(split.events ?? 0),
          event_rate: Number(split.event_rate ?? 0),
          all_records: Number(split.all_records ?? 0),
          hasMissing: Boolean(split.missing)
        };
      });
      
      setCategoricalBins(bins);
      
    } catch (error) {
      console.error('Error fetching categorical splits:', error);
      toast({
        title: "Error",
        description: errorMessage(error, "Failed to fetch categorical splits. Please try again."),
        variant: "destructive",
      });
    } finally {
      setIsLoading(false);
    }
  };

  const handleBinNumberChange = (index: number, newBinNumber: number) => {
    if (newBinNumber < 1 || newBinNumber > categoricalBins.length) {
      toast({
        title: "Invalid Bin Number",
        description: `Bin number must be between 1 and ${categoricalBins.length}`,
        variant: "destructive",
      });
      return;
    }

    setCategoricalBins(prev => {
      const newBins = [...prev];
      newBins[index] = { ...newBins[index], bin_number: newBinNumber };
      
      // Sort bins by bin_number to maintain order
      newBins.sort((a, b) => a.bin_number - b.bin_number);
      
      return newBins;
    });
  };

  const hasMissingValue = categoricalBins.some(bin => bin.values.includes(MISSING_VALUE));
  const missingSeparate = categoricalBins.some(isMissingOnlyBin);

  // Re-fetch statistics for the current bins (stale responses are harmless: last write wins per call order).
  const refreshStats = async (bins: CategoricalBinData[]) => {
    setIsEvaluating(true);
    try {
      const response = await apiService.evalSplit(nodeNumber, variableName, categoricalSplitsForApi(bins));
      setCategoricalBins(bins.map((bin, i) => ({
        ...bin,
        events: Number(response.eval_split[i]?.events ?? 0),
        event_rate: Number(response.eval_split[i]?.event_rate ?? 0),
        all_records: Number(response.eval_split[i]?.all_records ?? 0),
      })));
    } catch (error) {
      toast({ title: "Error", description: errorMessage(error, "Failed to evaluate splits."), variant: "destructive" });
    } finally {
      setIsEvaluating(false);
    }
  };

  const handleMissingSeparateChange = (separate: boolean) => {
    const updated = setMissingSeparate(categoricalBins, separate);
    setCategoricalBins(updated);
    refreshStats(updated);
  };

  const branchError = categoricalBins.length > MAX_BRANCHES
    ? `A node can have at most ${MAX_BRANCHES} branches (currently ${categoricalBins.length}). Merge some bins.`
    : categoricalBins.length > 0 && categoricalBins.length < 2 ? 'A split needs at least two branches.' : null;

  const handleSubmit = async () => {
    if (branchError) return;
    try {
      
      // First, delete any existing subtree
      await apiService.delSubTree(nodeNumber);
      
      // Call the addNode API (a bin holding only "Missing" becomes a separate missing node)
      const response = await apiService.addNode(nodeNumber, variableName, categoricalSplitsForApi(categoricalBins));
      
      if (response.success) {
        toast({
          title: "Success",
          description: "Categorical force split applied successfully!",
        });
        
        // Close the dialog and trigger tree refresh
        onSplit(variableName);
        onClose();
      } else {
        toast({
          title: "Error",
          description: response.message || "Failed to apply categorical force split.",
          variant: "destructive",
        });
      }
      
    } catch (error) {
      console.error('Error applying categorical force split:', error);
      toast({
        title: "Error",
        description: errorMessage(error, "Failed to apply categorical force split. Please try again."),
        variant: "destructive",
      });
    }
  };

  const handleCancel = () => {
    onClose();
  };

  const handleEditBins = (binIndex: number) => {
    setEditBinsDialog({
      isOpen: true,
      binIndex
    });
  };

  const handleEditBinsDialogClose = () => {
    setEditBinsDialog({
      isOpen: false,
      binIndex: 0
    });
  };

  const handleBinsUpdated = (updatedBins: CategoricalBinData[]) => {
    setCategoricalBins(updatedBins);
    toast({
      title: "Bins Updated",
      description: "Categorical bins have been successfully reorganized.",
    });
  };

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className="sm:max-w-[1000px] max-h-[85vh] flex flex-col">
        <DialogHeader className="flex-shrink-0">
          <DialogTitle>Categorical Splits - {variableName}</DialogTitle>
          <DialogDescription>
            Review and modify the categorical splits for {variableName} at Node {nodeNumber}. 
            Each bin contains specific categorical values with their event statistics.
          </DialogDescription>
        </DialogHeader>

        {hasMissingValue && (
          <label className="flex-shrink-0 flex items-center gap-2 text-sm font-medium cursor-pointer">
            <input
              type="checkbox"
              className="h-4 w-4"
              checked={missingSeparate}
              disabled={isEvaluating}
              onChange={(e) => handleMissingSeparateChange(e.target.checked)}
            />
            Keep missing values as a separate node
          </label>
        )}

        {/* Scrollable Content Area */}
        <div className="flex-1 overflow-hidden min-h-0">
          {isLoading ? (
            <div className="flex items-center justify-center py-8">
              <div className="animate-spin rounded-full h-6 w-6 border-b-2 border-primary"></div>
              <span className="ml-2 text-muted-foreground">Loading categorical splits...</span>
            </div>
          ) : categoricalBins.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">
              No categorical splits available.
            </div>
          ) : (
            <div className="h-full max-h-[400px] overflow-y-auto border rounded-lg">
              {/* Table Header */}
              <div className="sticky top-0 bg-background border-b z-10">
                <div className="grid grid-cols-11 gap-2 px-3 py-2 text-xs font-medium text-muted-foreground bg-muted/50">
                  <div className="col-span-1 text-center">Bin #</div>
                  <div className="col-span-5">Values</div>
                  <div className="col-span-2 text-right"># of records</div>
                  <div className="col-span-2 text-right">{regressionFlag === 1 ? 'Average' : 'Event Rate'}</div>
                  <div className="col-span-1 text-center">Actions</div>
                </div>
              </div>
              
              {/* Table Rows */}
              <div className="divide-y">
                {categoricalBins.map((bin, index) => (
                  <div key={index} className="grid grid-cols-11 gap-2 px-3 py-3 hover:bg-accent/30 transition-colors">
                    {/* Bin Number (Editable) */}
                    <div className="col-span-1 flex items-center justify-center">
                      <Input
                        type="number"
                        min="1"
                        max={categoricalBins.length}
                        value={bin.bin_number}
                        onChange={(e) => handleBinNumberChange(index, parseInt(e.target.value) || 1)}
                        className="h-7 text-xs text-center w-12"
                      />
                    </div>
                    
                    {/* Values */}
                    <div className="col-span-5">
                      <div className="flex flex-wrap gap-1">
                        {bin.values.map((value, valueIndex) => (
                          <Badge 
                            key={valueIndex} 
                            variant="secondary" 
                            className="text-xs px-2 py-1"
                          >
                            {value}
                          </Badge>
                        ))}
                      </div>
                    </div>
                    
                    {/* # of records */}
                    <div className="col-span-2 flex items-center justify-end">
                      {isEvaluating ? (
                        <div className="animate-pulse bg-muted h-5 w-12 rounded"></div>
                      ) : (
                        <span className="text-xs font-mono">
                          {bin.all_records.toLocaleString()}
                        </span>
                      )}
                    </div>
                    
                    {/* Event Rate / Average */}
                    <div className="col-span-2 flex items-center justify-end">
                      {isEvaluating ? (
                        <div className="animate-pulse bg-muted h-5 w-10 rounded"></div>
                      ) : (
                        <Badge 
                          variant={regressionFlag === 1 ? "outline" : bin.event_rate > 0.5 ? "default" : "outline"}
                          className="text-xs h-5 px-2"
                        >
                          {regressionFlag === 1
                            ? Number(bin.event_rate || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
                            : formatEventRate(bin.event_rate)}
                        </Badge>
                      )}
                    </div>
                    
                    
                    {/* Actions */}
                    <div className="col-span-1 flex items-center justify-center">
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-6 w-6 p-0"
                        onClick={() => handleEditBins(index)}
                        title="Edit bins and move values between them"
                      >
                        ✏️
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {branchError && <p className="flex-shrink-0 text-xs font-medium text-destructive">{branchError}</p>}

        <DialogFooter className="flex-shrink-0">
          <Button variant="outline" onClick={handleCancel}>
            Cancel
          </Button>
          <Button 
            onClick={handleSubmit} 
            disabled={isLoading || isEvaluating || categoricalBins.length === 0 || !!branchError}
          >
            Apply Categorical Split
          </Button>
        </DialogFooter>
      </DialogContent>

      {/* Edit Bins Dialog */}
      <EditCategoricalBinsDialog
        isOpen={editBinsDialog.isOpen}
        onClose={handleEditBinsDialogClose}
        bins={categoricalBins}
        onSave={handleBinsUpdated}
        nodeNumber={nodeNumber}
        variableName={variableName}
      />
    </Dialog>
  );
};

export default CategoricalSplitsDialog;
