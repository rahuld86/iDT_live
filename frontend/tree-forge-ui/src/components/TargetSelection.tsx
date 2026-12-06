import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useState, useEffect } from "react";
import { apiService, errorMessage, type TargetInfo } from "@/services/api";

interface TargetSelectionProps {
  columnNames: string[];
  selectedTarget: string;
  onTargetChange: (value: string) => void;
  selectedRegressionFlag: number;
  onRegressionFlagChange: (value: number) => void;
  /** Classification: the target value counted as the event (1). */
  eventValue?: string | null;
  onEventValueChange?: (value: string | null) => void;
  sampleData?: Record<string, any>[];
}

/** Target variable, problem type and (for classification) which value is the event.
 *  The suggestion is based on every row of the file (server-side), not the preview. */
const TargetSelection = ({
  columnNames,
  selectedTarget,
  onTargetChange,
  selectedRegressionFlag,
  onRegressionFlagChange,
  eventValue = null,
  onEventValueChange,
}: TargetSelectionProps) => {
  const [info, setInfo] = useState<TargetInfo | null>(null);
  const [infoError, setInfoError] = useState<string | null>(null);

  useEffect(() => {
    if (!selectedTarget) return;
    let cancelled = false;
    setInfo(null);
    setInfoError(null);
    apiService.targetInfo(selectedTarget)
      .then(result => {
        if (cancelled) return;
        setInfo(result);
        if (result.suggested_type !== null) onRegressionFlagChange(result.suggested_type);
        onEventValueChange?.(result.suggested_type === 0 ? result.suggested_event : null);
      })
      .catch(error => { if (!cancelled) setInfoError(errorMessage(error, 'Could not analyse this column.')); });
    return () => { cancelled = true; };
  }, [selectedTarget]);

  const binary = info?.distinct_count === 2;
  const classificationProblem = selectedRegressionFlag === 0 && info !== null && !binary
    ? `A binary classification target needs exactly 2 distinct values; this column has ${info.distinct_count}.`
    : null;
  const regressionProblem = selectedRegressionFlag === 1 && info !== null && !info.is_numeric
    ? 'Regression needs a numeric target; this column contains text.'
    : null;

  const describe = (): string | null => {
    if (!info) return null;
    const missing = info.missing_count ? ` ${info.missing_count} row(s) have no value and will be left out.` : '';
    if (info.suggested_type === 0) return `Suggested: Binary classification (2 values: ${info.values.join(', ')}).${missing}`;
    if (info.suggested_type === 1) return `Suggested: Regression (${info.distinct_count} distinct numeric values).${missing}`;
    return `This column has ${info.distinct_count} distinct text values, so it is not a binary or numeric target.${missing}`;
  };

  return (
    <Card className="shadow-card border-0">
      <CardHeader>
        <CardTitle>Select Target Variable</CardTitle>
        <CardDescription>
          Choose the variable you want to predict with your decision tree
        </CardDescription>
      </CardHeader>
      <CardContent>
        <div className="space-y-6">
          <div className="space-y-4">
            <Label htmlFor="target-variable" className="text-sm font-medium">
              Target Variable
            </Label>
            <Select value={selectedTarget} onValueChange={onTargetChange}>
              <SelectTrigger className={`w-full ${!selectedTarget ? 'border-destructive' : ''}`}>
                <SelectValue placeholder="Select target variable" />
              </SelectTrigger>
              <SelectContent>
                {columnNames.map((column) => (
                  <SelectItem key={column} value={column}>
                    {column}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {!selectedTarget && (
              <p className="text-sm text-destructive">
                Please select a target variable to continue
              </p>
            )}
          </div>

          {selectedTarget && (
            <div className="space-y-4">
              <Label htmlFor="regression-type" className="text-sm font-medium">
                Problem Type
              </Label>
              <Select
                value={selectedRegressionFlag.toString()}
                onValueChange={(value) => onRegressionFlagChange(Number(value))}
              >
                <SelectTrigger className="w-full">
                  <SelectValue placeholder="Select problem type" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="0">Binary Classification</SelectItem>
                  <SelectItem value="1">Regression</SelectItem>
                </SelectContent>
              </Select>
              {describe() && <p className="text-sm text-muted-foreground">{describe()}</p>}
              {infoError && <p className="text-sm text-destructive">{infoError}</p>}
              {(classificationProblem || regressionProblem) && (
                <p className="text-sm text-destructive">{classificationProblem || regressionProblem}</p>
              )}

              {selectedRegressionFlag === 0 && binary && info && (
                <div className="space-y-2">
                  <Label className="text-sm font-medium">Event value (counted as 1)</Label>
                  <Select value={eventValue ?? undefined} onValueChange={(value) => onEventValueChange?.(value)}>
                    <SelectTrigger className="w-full">
                      <SelectValue placeholder="Select the event value" />
                    </SelectTrigger>
                    <SelectContent>
                      {info.values.map(value => (
                        <SelectItem key={value} value={value}>{value}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs text-muted-foreground">
                    Event rates in the tree are the share of records with this value.
                  </p>
                </div>
              )}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
};

export default TargetSelection;
