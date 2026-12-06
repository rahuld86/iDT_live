import { useEffect } from "react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { HelpCircle } from "lucide-react";
import type { TreeAttributes } from "@/types";

interface TreeAttributesProps {
  attributes: TreeAttributes;
  onAttributeChange: (key: string, value: string) => void;
  regressionFlag?: number; // 0 = classification, 1 = regression
}

const TreeAttributes = ({ attributes, onAttributeChange, regressionFlag = 0 }: TreeAttributesProps) => {
  // Ensure criteria is RMSE in regression mode
  useEffect(() => {
    if (regressionFlag === 1 && attributes.criteria.toLowerCase() !== 'rmse') {
      onAttributeChange('criteria', 'rmse');
    }
  }, [regressionFlag]);
  return (
    <TooltipProvider>
      <Card className="shadow-card border-0">
        <CardHeader>
          <CardTitle>Define Tree Attributes</CardTitle>
          <CardDescription>
            Configure the parameters for your decision tree algorithm
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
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
                onChange={(e) => onAttributeChange('maxDepth', e.target.value)}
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
                onChange={(e) => onAttributeChange('minNodeSplit', e.target.value)}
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
                onChange={(e) => onAttributeChange('minLeafSize', e.target.value)}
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
                onChange={(e) => onAttributeChange('maxBranches', e.target.value)}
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
                <Select value={attributes.criteria} onValueChange={(value) => onAttributeChange('criteria', value)}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="rmse">RMSE</SelectItem>
                  </SelectContent>
                </Select>
              ) : (
                <Select value={attributes.criteria} onValueChange={(value) => onAttributeChange('criteria', value)}>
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
              <Select value={attributes.uniqueVar} onValueChange={(value) => onAttributeChange('uniqueVar', value)}>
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
              <Select value={attributes.monotonicSplits} onValueChange={(value) => onAttributeChange('monotonicSplits', value)}>
                <SelectTrigger className="md:w-1/2">
                  <SelectValue placeholder="0" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="0">0</SelectItem>
                  <SelectItem value="1">1</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
        </CardContent>
      </Card>
    </TooltipProvider>
  );
};

export default TreeAttributes;
