import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { cn } from "@/lib/utils";

interface DataTypesDefinitionProps {
  columnNames: string[];
  selectedTarget: string;
  dataTypes: Record<string, string>;
  onDataTypeChange: (column: string, type: string) => void;
  onBulkDataTypeChange?: (columns: string[], type: string) => void;
  isLoading?: boolean;
  sampleData?: Record<string, any>[];
  /** Variables suggested for dropping (ID-like / zero variance) with the reason. */
  dropReasons?: Record<string, string>;
}

// Prominent red styling so dropped variables stand out at a glance.
const DROP_TRIGGER = "border-red-600 bg-red-600 text-white font-semibold hover:bg-red-700 focus:ring-red-500 [&>svg]:text-white [&>svg]:opacity-100";
const DROP_ITEM = "text-red-600 font-semibold focus:bg-red-50 focus:text-red-700";

const DataTypesDefinition = ({
  columnNames,
  selectedTarget,
  dataTypes,
  onDataTypeChange,
  onBulkDataTypeChange,
  isLoading = false,
  sampleData = [],
  dropReasons = {}
}: DataTypesDefinitionProps) => {
  const suggestedCount = Object.keys(dropReasons).filter(c => c !== selectedTarget).length;
  const remainingColumns = columnNames.filter(col => col !== selectedTarget);
  const [selectedColumns, setSelectedColumns] = useState<Set<string>>(new Set());
  const [lastSelectedIndex, setLastSelectedIndex] = useState<number>(-1);

  // Helper function to get 2 unique example values for a column
  const getExampleValues = (column: string): string => {
    if (!sampleData || sampleData.length === 0) return "N/A";

    const uniqueValues = new Set<string>();
    let hasValue = false;

    for (let i = 0; i < sampleData.length && uniqueValues.size < 2; i++) {
      const value = sampleData[i][column];
      if (value !== null && value !== undefined && value !== '') {
        uniqueValues.add(String(value));
        hasValue = true;
      }
    }

    // If no values found (all missing), return "missing"
    if (!hasValue) return "missing";

    // Return unique values
    return Array.from(uniqueValues).join(", ");
  };

  // Handle individual checkbox selection
  const handleColumnSelect = (column: string, checked: boolean) => {
    const newSelected = new Set(selectedColumns);
    if (checked) {
      newSelected.add(column);
    } else {
      newSelected.delete(column);
    }
    setSelectedColumns(newSelected);
  };

  // Handle checkbox click with shift for range selection
  const handleColumnClick = (column: string, index: number, checked: boolean, event?: React.MouseEvent) => {
    const isShiftPressed = event?.shiftKey;
    
    if (isShiftPressed && lastSelectedIndex !== -1) {
      // Shift+click - range selection
      const start = Math.min(lastSelectedIndex, index);
      const end = Math.max(lastSelectedIndex, index);
      const newSelected = new Set(selectedColumns);
      
      for (let i = start; i <= end; i++) {
        newSelected.add(remainingColumns[i]);
      }
      setSelectedColumns(newSelected);
    } else {
      // Regular click - single selection
      handleColumnSelect(column, checked);
      setLastSelectedIndex(index);
    }
  };

  // Select all / deselect all
  const handleSelectAll = (checked: boolean) => {
    if (checked) {
      setSelectedColumns(new Set(remainingColumns));
    } else {
      setSelectedColumns(new Set());
    }
  };

  // Bulk data type change
  const handleBulkTypeChange = (type: string) => {
    if (onBulkDataTypeChange && selectedColumns.size > 0) {
      onBulkDataTypeChange(Array.from(selectedColumns), type);
      setSelectedColumns(new Set()); // Clear selection after bulk change
    }
  };

  const allSelected = selectedColumns.size === remainingColumns.length && remainingColumns.length > 0;
  const someSelected = selectedColumns.size > 0 && selectedColumns.size < remainingColumns.length;

  return (
    <Card className="shadow-card border-0 max-w-5xl mx-auto">
      <CardHeader>
        <CardTitle>Define Data Types</CardTitle>
        <CardDescription>
          Specify the data type for each variable to build an optimal decision tree.
          Hold Shift to select a range of variables.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {suggestedCount > 0 && (
          <div className="mb-4 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            <AlertTriangle className="mt-0.5 h-4 w-4 flex-shrink-0" />
            <span>
              {suggestedCount} variable{suggestedCount > 1 ? 's look' : ' looks'} like an ID / primary key or
              {suggestedCount > 1 ? ' have' : ' has'} zero variance, so {suggestedCount > 1 ? 'they were' : 'it was'} set to <strong>Drop</strong>.
              Change the dropdown if you want to keep {suggestedCount > 1 ? 'any of them' : 'it'}.
            </span>
          </div>
        )}

        {/* Bulk Actions */}
        {selectedColumns.size > 0 && onBulkDataTypeChange && (
          <div className="mb-4 p-3 bg-muted/50 rounded-lg border">
            <div className="flex items-center justify-between">
              <span className="text-sm font-medium">
                {selectedColumns.size} variable{selectedColumns.size > 1 ? 's' : ''} selected
              </span>
              <div className="flex items-center gap-2">
                <span className="text-sm text-muted-foreground">Set all to:</span>
                <Button 
                  size="sm" 
                  variant="outline"
                  onClick={() => handleBulkTypeChange('categorical')}
                >
                  Categorical
                </Button>
                <Button 
                  size="sm" 
                  variant="outline"
                  onClick={() => handleBulkTypeChange('numerical')}
                >
                  Numerical
                </Button>
                <Button 
                  size="sm" 
                  className="bg-red-600 text-white hover:bg-red-700"
                  onClick={() => handleBulkTypeChange('drop')}
                >
                  Drop
                </Button>
              </div>
            </div>
          </div>
        )}

        {/* Select All */}
        <div className="mb-3 flex items-center gap-2 p-2 border-b">
          <Checkbox
            checked={allSelected}
            ref={(el) => {
              if (el) el.indeterminate = someSelected;
            }}
            onCheckedChange={handleSelectAll}
          />
          <Label className="text-sm font-medium cursor-pointer">
            Select All ({remainingColumns.length} variables)
          </Label>
        </div>

        {/* Variables List - More Compact */}
        <div className="space-y-2 max-h-96 overflow-y-auto">
          {isLoading ? (
            // Show loading skeletons
            remainingColumns.map((column) => (
              <div key={column} className="flex items-center gap-3 p-2 border border-border rounded">
                <Skeleton className="w-4 h-4" />
                <Skeleton className="w-40 h-4" />
                <Skeleton className="flex-1 h-4" />
                <Skeleton className="w-32 h-8" />
              </div>
            ))
          ) : (
            // Show actual form
            remainingColumns.map((column, index) => {
              const isSelected = selectedColumns.has(column);
              const exampleValues = getExampleValues(column);
              const currentType = dataTypes[column] || "categorical";
              const isDropped = currentType === "drop";
              const dropReason = dropReasons[column];
              return (
                <div
                  key={column}
                  className={cn(
                    "flex items-center gap-3 p-2 border rounded transition-colors cursor-pointer",
                    isSelected ? 'bg-primary/5 border-primary/20' : 'border-border hover:bg-muted/30',
                    isDropped && !isSelected && 'bg-red-50/60 border-red-200'
                  )}
                  onClick={(event) => {
                    // Only handle clicks on the row, not on the select dropdown
                    if ((event.target as HTMLElement).closest('[role="combobox"]')) {
                      return;
                    }
                    handleColumnClick(column, index, !isSelected, event);
                  }}
                >
                  <Checkbox
                    checked={isSelected}
                    readOnly
                    className="pointer-events-none"
                  />
                  <Label
                    htmlFor={`type-${column}`}
                    className={cn(
                      "w-40 font-medium cursor-pointer text-sm pointer-events-none truncate",
                      isDropped && "text-red-700 line-through decoration-red-400"
                    )}
                    title={column}
                  >
                    {column}
                  </Label>
                  <div className="flex-1 min-w-0 flex items-center gap-2 pointer-events-none">
                    {dropReason && (
                      <span
                        className="pointer-events-auto inline-flex flex-shrink-0 items-center gap-1 rounded-full border border-red-300 bg-red-100 px-2 py-0.5 text-[11px] font-semibold text-red-700"
                        title={dropReason}
                      >
                        <AlertTriangle className="h-3 w-3" />
                        {dropReason.startsWith('Zero variance') ? 'Zero variance' : 'ID / key'}
                      </span>
                    )}
                    <span className="text-sm text-muted-foreground truncate" title={dropReason ? `${dropReason}. Examples: ${exampleValues}` : exampleValues}>
                      {dropReason ? `${dropReason} · ${exampleValues}` : exampleValues}
                    </span>
                  </div>
                  <div onClick={(e) => e.stopPropagation()}>
                    <Select
                      value={currentType}
                      onValueChange={(value) => onDataTypeChange(column, value)}
                    >
                      <SelectTrigger className={cn("w-32 h-8 text-xs", isDropped && DROP_TRIGGER)}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="categorical">Categorical</SelectItem>
                        <SelectItem value="numerical">Numerical</SelectItem>
                        <SelectItem value="drop" className={DROP_ITEM}>Drop</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </CardContent>
    </Card>
  );
};

export default DataTypesDefinition;
