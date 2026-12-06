import { useState, useEffect } from "react";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { HelpCircle } from "lucide-react";
import { TreeAttributes } from "@/types";
import { useToast } from "@/hooks/use-toast";
import { apiService, errorMessage } from "@/services/api";

interface TreeAttributesDialogProps {
  isOpen: boolean;
  onClose: () => void;
  currentAttributes: TreeAttributes;
  onAttributesUpdated?: (attributes: TreeAttributes) => void;
}

const TreeAttributesDialog = ({ 
  isOpen, 
  onClose, 
  currentAttributes, 
  onAttributesUpdated 
}: TreeAttributesDialogProps) => {
  const { toast } = useToast();
  const [attributes, setAttributes] = useState<TreeAttributes>(currentAttributes);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [regressionFlag, setRegressionFlag] = useState<number>(0);

  // Update local state when dialog opens with new current attributes
  useEffect(() => {
    if (isOpen) {
      setAttributes(currentAttributes);
      // Fetch regression flag to toggle criteria options
      apiService.getRegressionFlag()
        .then((res) => {
          const flag = res?.regression_flag ?? 0;
          setRegressionFlag(flag);
          // Force criteria to RMSE when regression
          if (flag === 1 && attributes.criteria.toLowerCase() !== 'rmse') {
            setAttributes(prev => ({ ...prev, criteria: 'rmse' }));
          }
        })
        .catch(() => setRegressionFlag(0));
    }
  }, [isOpen, currentAttributes]);

  const handleAttributeChange = (key: string, value: string) => {
    setAttributes(prev => ({ ...prev, [key]: value }));
  };

  const handleSubmit = async () => {
    setIsSubmitting(true);
    try {
      // Convert string values to numbers for API call
      const apiParams = {
        max_depth: parseInt(attributes.maxDepth, 10),
        min_node_split: parseInt(attributes.minNodeSplit, 10),
        min_leaf_size: parseInt(attributes.minLeafSize, 10),
        max_branches: parseInt(attributes.maxBranches, 10),
        criteria: attributes.criteria,
        unique_var: parseInt(attributes.uniqueVar, 10),
        monotonic: parseInt(attributes.monotonicSplits, 10)
      };

      const result = await apiService.defineHyperparameters(apiParams);

      toast({
        title: "Success",
        description: "Tree attributes updated successfully!"
      });
      result.warnings?.forEach(warning => toast({ title: "Check tree attributes", description: warning }));

      // Notify parent component of the update
      if (onAttributesUpdated) {
        onAttributesUpdated(attributes);
      }

      onClose();
    } catch (error) {
      console.error('Error updating tree attributes:', error);
      toast({
        title: "Error",
        description: errorMessage(error, "Failed to update tree attributes. Please try again."),
        variant: "destructive"
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCancel = () => {
    // Reset to original attributes
    setAttributes(currentAttributes);
    onClose();
  };

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Modify Tree Attributes</DialogTitle>
          <DialogDescription>
            Configure the parameters for your decision tree algorithm
          </DialogDescription>
        </DialogHeader>
        
        <TooltipProvider>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6 py-4">
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="max-depth">Max Depth</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>How many layers the tree may contain below the root (root node is layer 0). Between 1 and 12.</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              <Input
                id="max-depth"
                type="number"
                min={1}
                max={12}
                value={attributes.maxDepth}
                onChange={(e) => handleAttributeChange('maxDepth', e.target.value)}
                placeholder="5"
              />
            </div>
            
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="min-node-split">Min Node Split</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>Nodes with fewer records than this are not split further by auto-build / auto-train. Should be at least 2 × Min Leaf Size.</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              <Input
                id="min-node-split"
                type="number"
                min={2}
                value={attributes.minNodeSplit}
                onChange={(e) => handleAttributeChange('minNodeSplit', e.target.value)}
                placeholder="500"
              />
            </div>
            
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="min-leaf-size">Min Leaf Size</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>Minimum number of records each branch of an automatic split must contain.</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              <Input
                id="min-leaf-size"
                type="number"
                min={1}
                value={attributes.minLeafSize}
                onChange={(e) => handleAttributeChange('minLeafSize', e.target.value)}
                placeholder="100"
              />
            </div>
            
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="max-branches">Max Branches</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>Maximum number of branches an automatic split may create. Between 2 and 9.</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              <Input
                id="max-branches"
                type="number"
                min={2}
                max={9}
                value={attributes.maxBranches}
                onChange={(e) => handleAttributeChange('maxBranches', e.target.value)}
                placeholder="5"
              />
            </div>
            
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="criteria">Criteria</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>How the best grouping of bins is chosen: lowest weighted Entropy or Gini impurity (classification), lowest RMSE (regression).</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              {regressionFlag === 1 ? (
                <Select value={attributes.criteria} onValueChange={(value) => handleAttributeChange('criteria', value)}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="rmse">RMSE</SelectItem>
                  </SelectContent>
                </Select>
              ) : (
                <Select value={attributes.criteria} onValueChange={(value) => handleAttributeChange('criteria', value)}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="entropy">Entropy</SelectItem>
                    <SelectItem value="gini">Gini</SelectItem>
                  </SelectContent>
                </Select>
              )}
            </div>
            
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="unique-var">Unique Var</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>1 = a variable is not reused further down the same branch (auto-build, auto-train and Find Split). 0 = no restriction.</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              <Select value={attributes.uniqueVar} onValueChange={(value) => handleAttributeChange('uniqueVar', value)}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="0">0</SelectItem>
                  <SelectItem value="1">1</SelectItem>
                </SelectContent>
              </Select>
            </div>
            
            <div className="space-y-2 md:col-span-2">
              <div className="flex items-center gap-2">
                <Label htmlFor="monotonic-splits">Monotonic Splits</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>1 = automatic splits must rank order (event rate / average strictly rising or falling across bins; the separate Missing bin is ignored). 0 = no restriction.</p>
                  </TooltipContent>
                </Tooltip>
              </div>
              <Select value={attributes.monotonicSplits} onValueChange={(value) => handleAttributeChange('monotonicSplits', value)}>
                <SelectTrigger className="md:w-1/2">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="0">0</SelectItem>
                  <SelectItem value="1">1</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
        </TooltipProvider>

        <DialogFooter>
          <Button variant="outline" onClick={handleCancel} disabled={isSubmitting}>
            Cancel
          </Button>
          <Button onClick={handleSubmit} disabled={isSubmitting}>
            {isSubmitting ? "Updating..." : "Submit"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default TreeAttributesDialog;
