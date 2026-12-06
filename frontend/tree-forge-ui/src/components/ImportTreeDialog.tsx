import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Upload, Link, FileText, Database } from "lucide-react";
import { useToast } from "@/hooks/use-toast";

type UploadMethod = "file" | "url";

/** What a saved tree needs from its data file (read from the tree JSON in the browser). */
export interface TreeDataRequirement {
  expectedColumns: string[];
  originalFileName?: string | null;
}

interface ImportTreeDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onImport: (file: File | string, dataFile?: File | string) => void | Promise<void>;
  /** Set by the parent when the server asked for the data file (e.g. URL imports). */
  dataRequirement?: TreeDataRequirement | null;
}

const isCsvName = (name: string) => name.toLowerCase().split('?')[0].endsWith('.csv');

/** Columns a saved tree needs, by the names they have in the user's CSV. */
const requirementFromTree = (tree: any): TreeDataRequirement | null => {
  if (!tree || !Array.isArray(tree.mapper)) return null;
  const renames: Record<string, string> = tree.column_renames || {};
  const originalOf = Object.fromEntries(Object.entries(renames).map(([from, to]) => [to, from]));
  const used = tree.mapper
    .filter((row: any) => row && (row.datatype === 'numerical' || row.datatype === 'categorical'))
    .map((row: any) => String(row.column_name));
  if (tree.badflag) used.push(String(tree.badflag));
  return {
    expectedColumns: used.map((col: string) => originalOf[col] ?? col),
    originalFileName: tree.file_name ?? null,
  };
};

const ImportTreeDialog: React.FC<ImportTreeDialogProps> = ({
  isOpen,
  onClose,
  onImport,
  dataRequirement,
}) => {
  const [uploadMethod, setUploadMethod] = useState<UploadMethod>("file");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [dataFile, setDataFile] = useState<File | null>(null);
  const [fileUrl, setFileUrl] = useState("");
  const [dataUrl, setDataUrl] = useState("");
  const [localRequirement, setLocalRequirement] = useState<TreeDataRequirement | null>(null);
  const [isImporting, setIsImporting] = useState(false);
  const { toast } = useToast();

  const requirement = localRequirement ?? dataRequirement ?? null;
  // A saved tree (JSON) also needs its data file; a CSV is imported on its own.
  const needsData = uploadMethod === "file"
    ? !!selectedFile && !isCsvName(selectedFile.name)
    : !!fileUrl.trim() && !isCsvName(fileUrl.trim());

  useEffect(() => {
    setLocalRequirement(null);
    if (!selectedFile || isCsvName(selectedFile.name)) return;
    let cancelled = false;
    selectedFile.text()
      .then(text => {
        if (cancelled) return;
        const parsed = requirementFromTree(JSON.parse(text));
        if (!parsed) throw new Error('not a tree');
        setLocalRequirement(parsed);
      })
      .catch(() => {
        if (!cancelled) {
          toast({
            title: "Not a Saved Tree",
            description: "This JSON file is not a saved decision tree (no 'mapper' found).",
            variant: "destructive",
          });
        }
      });
    return () => { cancelled = true; };
  }, [selectedFile]);

  const handleFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const fileName = file.name.toLowerCase();
    if (!fileName.endsWith('.json') && !fileName.endsWith('.csv')) {
      toast({ title: "Invalid File Type", description: "Please select a JSON or CSV file.", variant: "destructive" });
      return;
    }
    setSelectedFile(file);
  };

  const handleDataFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (!isCsvName(file.name)) {
      toast({ title: "Invalid File Type", description: "The data file must be a CSV file.", variant: "destructive" });
      return;
    }
    setDataFile(file);
  };

  const runImport = async (file: File | string, data?: File | string) => {
    setIsImporting(true);
    try {
      await onImport(file, data);
    } finally {
      setIsImporting(false);
    }
  };

  const handleImport = () => {
    if (isImporting) return;
    if (uploadMethod === "file") {
      if (!selectedFile) {
        toast({ title: "No File Selected", description: "Please select a JSON or CSV file to import.", variant: "destructive" });
        return;
      }
      if (needsData && !dataFile) {
        toast({
          title: "Data File Required",
          description: "Please also select the CSV data file this tree was built on.",
          variant: "destructive",
        });
        return;
      }
      runImport(selectedFile, needsData ? dataFile ?? undefined : undefined);
    } else {
      if (!fileUrl.trim()) {
        toast({ title: "No URL Provided", description: "Please enter a URL to import from.", variant: "destructive" });
        return;
      }
      if (needsData && !dataUrl.trim()) {
        toast({
          title: "Data File Required",
          description: "Please also enter the URL / S3 path of the CSV data file this tree was built on.",
          variant: "destructive",
        });
        return;
      }
      runImport(fileUrl.trim(), needsData ? dataUrl.trim() : undefined);
    }
  };

  const handleClose = () => {
    setSelectedFile(null);
    setDataFile(null);
    setFileUrl("");
    setDataUrl("");
    setUploadMethod("file");
    onClose();
  };

  const requirementNote = needsData && (
    <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 space-y-1">
      <p className="font-medium">
        Uploaded data is not stored on the server, so please provide the data file this tree was built on
        {requirement?.originalFileName ? <> (originally <span className="font-mono">{requirement.originalFileName}</span>)</> : null}.
      </p>
      {requirement && requirement.expectedColumns.length > 0 && (
        <p>
          It must contain these columns (other columns are ignored):{" "}
          <span className="font-mono">{requirement.expectedColumns.join(", ")}</span>
        </p>
      )}
    </div>
  );

  return (
    <Dialog open={isOpen} onOpenChange={handleClose}>
      <DialogContent className="sm:max-w-[560px] max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FileText className="h-5 w-5" />
            Import Decision Tree
          </DialogTitle>
          <DialogDescription>
            Upload a saved tree (JSON) together with the CSV data it was built on, or a CSV file with raw data
            to start a new tree.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-6">
          {/* Method Selection */}
          <div className="flex gap-4">
            <Button
              variant={uploadMethod === "file" ? "default" : "outline"}
              onClick={() => setUploadMethod("file")}
              className="flex-1"
            >
              <Upload className="h-4 w-4 mr-2" />
              Upload File
            </Button>
            <Button
              variant={uploadMethod === "url" ? "default" : "outline"}
              onClick={() => setUploadMethod("url")}
              className="flex-1"
            >
              <Link className="h-4 w-4 mr-2" />
              From URL
            </Button>
          </div>

          {uploadMethod === "file" && (
            <div className="space-y-4">
              <Label htmlFor="file-upload" className="text-sm font-medium">
                1. Tree (JSON) or data (CSV) file
              </Label>
              <div className="border-2 border-dashed border-border rounded-lg p-5 text-center">
                <Upload className="h-10 w-10 mx-auto mb-3 text-muted-foreground" />
                <input id="file-upload" type="file" accept=".json,.csv" onChange={handleFileChange} className="hidden" />
                <Label htmlFor="file-upload" className="cursor-pointer text-primary hover:text-primary/80">
                  Click to browse files
                </Label>
                <p className="text-sm text-muted-foreground mt-2">JSON and CSV files are supported</p>
                {selectedFile && (
                  <div className="mt-3 p-2 border border-border rounded bg-accent/10">
                    <p className="text-sm font-medium">{selectedFile.name}</p>
                    <p className="text-xs text-muted-foreground">{(selectedFile.size / 1024).toFixed(1)} KB</p>
                  </div>
                )}
              </div>

              {needsData && (
                <div className="space-y-3">
                  <Label htmlFor="data-upload" className="text-sm font-medium">
                    2. Data file (CSV) used to build this tree
                  </Label>
                  {requirementNote}
                  <div className="border-2 border-dashed border-border rounded-lg p-4 text-center">
                    <Database className="h-8 w-8 mx-auto mb-2 text-muted-foreground" />
                    <input id="data-upload" type="file" accept=".csv" onChange={handleDataFileChange} className="hidden" />
                    <Label htmlFor="data-upload" className="cursor-pointer text-primary hover:text-primary/80">
                      Select the CSV data file
                    </Label>
                    {dataFile && (
                      <div className="mt-3 p-2 border border-border rounded bg-accent/10">
                        <p className="text-sm font-medium">{dataFile.name}</p>
                        <p className="text-xs text-muted-foreground">{(dataFile.size / 1024).toFixed(1)} KB</p>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {uploadMethod === "url" && (
            <div className="space-y-4">
              <Label htmlFor="file-url" className="text-sm font-medium">
                1. Tree (JSON) or data (CSV) URL / S3 path
              </Label>
              <Input
                id="file-url"
                type="text"
                placeholder="https://example.com/tree.json or s3://bucket-name/path/to/file.csv"
                value={fileUrl}
                onChange={(e) => setFileUrl(e.target.value)}
              />
              {needsData && (
                <div className="space-y-3">
                  <Label htmlFor="data-url" className="text-sm font-medium">
                    2. Data file (CSV) URL / S3 path used to build this tree
                  </Label>
                  {requirementNote}
                  <Input
                    id="data-url"
                    type="text"
                    placeholder="https://example.com/data.csv or s3://bucket-name/path/to/data.csv"
                    value={dataUrl}
                    onChange={(e) => setDataUrl(e.target.value)}
                  />
                </div>
              )}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={handleClose} disabled={isImporting}>Cancel</Button>
          <Button onClick={handleImport} disabled={isImporting}>{isImporting ? "Importing..." : "Import"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default ImportTreeDialog;
