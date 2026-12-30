import React, { useMemo, useState, useEffect } from 'react';
import { Card, CardContent } from '@/components/ui/card';
import { hierarchy, tree as d3Tree } from 'd3-hierarchy';
import { NodeMasterData, ColorConfig } from '@/types';
import TreeNodeContextMenu from './TreeNodeContextMenu';
import ForceSplitDialog from './ForceSplitDialog';
import EditSplitDialog from './EditSplitDialog';
import AddLabelDialog from './AddLabelDialog';
import { apiService, errorMessage } from '@/services/api';
import { useToast } from '@/hooks/use-toast';
import { ToastAction } from '@/components/ui/toast';
import { formatContinuousBound, formatContinuousRange, formatEventRate, indexChildren, truncateText } from '@/lib/tree-utils';

// Node card footprint and spacing. The tidy-tree layout guarantees at least
// H_GAP between any two nodes on the same level, so nodes never overlap.
const NODE_WIDTH = 200;
const NODE_HEIGHT = 120;
const H_GAP = 40;          // horizontal gap between neighbouring nodes
const LEVEL_GAP = 80;      // vertical gap between levels (expand button + connector)
const LEVEL_HEIGHT = NODE_HEIGHT + LEVEL_GAP;
const PADDING = 40;

/** Human-readable branch condition for a node, matching the rule actually applied. */
const describeBranch = (node: NodeMasterData): string => {
  const missingOnly = node.missing === 1 && (node.lower_bound === null || node.lower_bound === undefined
    || node.upper_bound === null || node.upper_bound === undefined);
  if (missingOnly) return 'Missing only';
  const withMissing = (text: string) => (node.missing === 1 ? `${text}, Missing` : text);
  if (Array.isArray(node.list_values)) return withMissing(node.list_values.join(', '));
  const lower = formatContinuousBound(node.lower_bound);
  const upper = formatContinuousBound(node.upper_bound);
  const branch = String(node.node_branch ?? '').trim();
  if (branch.startsWith('<=') && upper !== null) return withMissing(`≤ ${upper}`);
  if (branch.startsWith('>') && lower !== null) return withMissing(`> ${lower}`);
  const range = formatContinuousRange(node.lower_bound, node.upper_bound);
  if (range) return withMissing(`(${lower}, ${upper}]`);
  return withMissing(node.list_values ? String(node.list_values) : '');
};

interface TreeNode {
  data: NodeMasterData;
  children?: TreeNode[];
  x?: number;
  y?: number;
}

interface DecisionTreeRendererProps {
  nodeMaster: NodeMasterData[];
  zoom?: number;
  expandedNodes: Set<number>;
  onToggleNodeExpansion: (nodeNumber: number) => void;
  colorConfig?: ColorConfig;
  onTreeRefresh?: () => void;
  regressionFlag?: number; // 0 = Binary Classification, 1 = Regression
}

const DecisionTreeRenderer: React.FC<DecisionTreeRendererProps> = ({ 
  nodeMaster, 
  zoom = 1, 
  expandedNodes, 
  onToggleNodeExpansion,
  colorConfig = { mode: 'split', color1: '#ef4444', color2: '#ffffff' },
  onTreeRefresh,
  regressionFlag = 0
}) => {
  const { toast } = useToast();
  const reportError = (title: string, error: unknown) => {
    console.error(title, error);
    toast({ title, description: errorMessage(error), variant: 'destructive' });
  };

  // Context menu state
  const [contextMenu, setContextMenu] = useState<{
    isOpen: boolean;
    position: { x: number; y: number };
    nodeNumber: number | null;
  }>({
    isOpen: false,
    position: { x: 0, y: 0 },
    nodeNumber: null
  });

  // Copy/paste state. The copied node is remembered by its branch (its position
  // in the tree), because node numbers are reused after deletes.
  const [copiedBranch, setCopiedBranch] = useState<string | null>(null);
  const copiedNode = copiedBranch === null ? undefined
    : nodeMaster.find(node => String(node.branch) === copiedBranch);
  const copiedNodeNumber = copiedNode ? copiedNode.node_number : null;

  // Force split dialog state
  const [forceSplitDialog, setForceSplitDialog] = useState<{
    isOpen: boolean;
    nodeNumber: number | null;
  }>({
    isOpen: false,
    nodeNumber: null
  });

  // Edit split dialog state
  const [editSplitDialog, setEditSplitDialog] = useState<{
    isOpen: boolean;
    nodeNumber: number | null;
    variableName: string;
  }>({
    isOpen: false,
    nodeNumber: null,
    variableName: '',
  });

  // Add label dialog state
  const [addLabelDialog, setAddLabelDialog] = useState<{
    isOpen: boolean;
    nodeNumber: number | null;
    existingLabel: string | null;
  }>({
    isOpen: false,
    nodeNumber: null,
    existingLabel: null,
  });

  // Cleanup tooltips on component unmount
  useEffect(() => {
    return () => {
      // Clean up any remaining tooltips when component unmounts
      const tooltips = document.querySelectorAll('[id^="tooltip-"]');
      tooltips.forEach(tooltip => {
        if (tooltip.parentNode) {
          tooltip.parentNode.removeChild(tooltip);
        }
      });
    };
  }, []);

  // Context menu handlers
  const handleNodeRightClick = (event: React.MouseEvent, nodeNumber: number) => {
    event.preventDefault();
    event.stopPropagation();
    
    setContextMenu({
      isOpen: true,
      position: { x: event.clientX, y: event.clientY },
      nodeNumber
    });
  };

  const handleContextMenuClose = () => {
    setContextMenu({
      isOpen: false,
      position: { x: 0, y: 0 },
      nodeNumber: null
    });
  };

  // Force split dialog handlers
  const handleForceSplitDialogClose = () => {
    setForceSplitDialog({
      isOpen: false,
      nodeNumber: null
    });
  };

  // Edit split dialog handlers
  const handleEditSplitDialogClose = () => {
    setEditSplitDialog({
      isOpen: false,
      nodeNumber: null,
      variableName: ''
    });
  };

  // Add label dialog handlers
  const handleAddLabelDialogClose = () => {
    setAddLabelDialog({
      isOpen: false,
      nodeNumber: null,
      existingLabel: null
    });
  };

  const handleLabelAdded = () => {
    // Close the dialog
    handleAddLabelDialogClose();
    
    // Refresh the tree after adding label
    onTreeRefresh();
  };

  // Tree as it was when a split dialog opened, for Undo after the split is applied.
  const [dialogSnapshot, setDialogSnapshot] = useState<NodeMasterData[] | null>(null);

  const handleForceSplit = async (_selectedVariable: string) => {
    const nodeNumber = forceSplitDialog.nodeNumber;
    handleForceSplitDialogClose();
    if (dialogSnapshot) offerUndo(dialogSnapshot, `Node ${nodeNumber} split`);
    onTreeRefresh();
  };

  const handleEditSplit = async (_selectedVariable: string) => {
    const nodeNumber = editSplitDialog.nodeNumber;
    handleEditSplitDialogClose();
    if (dialogSnapshot) offerUndo(dialogSnapshot, `Split of node ${nodeNumber} updated`);
    onTreeRefresh();
  };

  const hasChildren = (nodeNumber: number) => nodeMaster.some(node => node.parent_node === nodeNumber);

  /** Toast with a one-step Undo that puts ``snapshot`` back. */
  function offerUndo(snapshot: NodeMasterData[], done: string) {
    toast({
      title: done,
      action: (
        <ToastAction altText="Undo" onClick={async () => {
          try {
            await apiService.restoreTree(snapshot);
          } catch (error) {
            reportError('Undo failed', error);
          } finally {
            onTreeRefresh?.();
          }
        }}>Undo</ToastAction>
      ),
    });
  }

  /** Run a tree-changing action and offer a one-step Undo afterwards. */
  const runWithUndo = async (title: string, done: string, action: () => Promise<unknown>) => {
    const snapshot = nodeMaster.map(node => ({ ...node }));
    try {
      await action();
      offerUndo(snapshot, done);
    } catch (error) {
      reportError(title, error);
    } finally {
      onTreeRefresh?.();
    }
  };

  const confirmReplace = (nodeNumber: number, what: string) =>
    !hasChildren(nodeNumber) || window.confirm(
      `Node ${nodeNumber} already has a subtree. ${what} will replace it. Continue?\n(You can undo this once.)`);

  const handleContextMenuAction = async (action: string) => {
    const nodeNumber = contextMenu.nodeNumber;
    if (!nodeNumber) return;

    switch (action) {
      case 'auto-train':
        if (!confirmReplace(nodeNumber, 'Auto train')) return;
        // The server replaces the subtree in the same request, so a failure leaves it intact.
        await runWithUndo('Auto train failed', `Node ${nodeNumber} trained`,
          () => apiService.autoTrainSubTree(nodeNumber));
        break;
      case 'find-split':
        if (!confirmReplace(nodeNumber, 'Find split')) return;
        await runWithUndo('Find split failed', `Node ${nodeNumber} split`,
          () => apiService.findSplit(nodeNumber, hasChildren(nodeNumber)));
        break;
      case 'force-split':
        if (!confirmReplace(nodeNumber, 'Force split')) return;
        setDialogSnapshot(nodeMaster.map(node => ({ ...node })));
        setForceSplitDialog({ isOpen: true, nodeNumber });
        break;
      case 'edit-split': {
        const childNodes = nodeMaster.filter(node => node.parent_node === nodeNumber);
        if (childNodes.length > 0 && childNodes[0].variable) {
          setDialogSnapshot(nodeMaster.map(node => ({ ...node })));
          setEditSplitDialog({ isOpen: true, nodeNumber, variableName: childNodes[0].variable });
        } else {
          toast({ title: 'Nothing to edit', description: `Node ${nodeNumber} is not split.`, variant: 'destructive' });
        }
        break;
      }
      case 'add-label': {
        const nodeData = nodeMaster.find(node => node.node_number === nodeNumber);
        setAddLabelDialog({ isOpen: true, nodeNumber, existingLabel: nodeData?.node_label || null });
        break;
      }
      case 'delete-subtree':
        if (!window.confirm(`Delete everything below node ${nodeNumber}?\n(You can undo this once.)`)) return;
        await runWithUndo('Delete subtree failed', `Subtree of node ${nodeNumber} deleted`,
          () => apiService.delSubTree(nodeNumber));
        break;
      case 'copy-subtree': {
        const node = nodeMaster.find(n => n.node_number === nodeNumber);
        if (!node || !hasChildren(nodeNumber)) {
          toast({ title: 'Nothing to copy', description: `Node ${nodeNumber} has no subtree.`, variant: 'destructive' });
          return;
        }
        setCopiedBranch(String(node.branch));
        toast({ title: 'Subtree copied', description: `Right-click another node and choose Paste to apply node ${nodeNumber}'s splits there.` });
        break;
      }
      case 'paste-subtree': {
        if (!copiedNodeNumber) {
          setCopiedBranch(null);
          toast({ title: 'Nothing to paste', description: 'The copied node no longer exists. Copy it again.', variant: 'destructive' });
          return;
        }
        if (!confirmReplace(nodeNumber, 'Pasting')) return;
        // One request: the server captures the copied subtree before replacing the target's.
        await runWithUndo('Paste subtree failed', `Subtree pasted onto node ${nodeNumber}`,
          () => apiService.copyNode(copiedNodeNumber, nodeNumber));
        break;
      }
      default:
    }
  };

  // Compute normalization range for regression 'average' values
  const regressionRange = useMemo(() => {
    if (regressionFlag !== 1 || !nodeMaster || nodeMaster.length === 0) {
      return { min: 0, max: 1 };
    }
    let min = Infinity;
    let max = -Infinity;
    for (const n of nodeMaster) {
      const v = typeof n.event_rate === 'number' ? n.event_rate : Number(n.event_rate);
      if (!isNaN(v)) {
        if (v < min) min = v;
        if (v > max) max = v;
      }
    }
    if (!isFinite(min) || !isFinite(max) || min === max) {
      // Fallback to a sensible range to avoid NaN colors
      return { min: 0, max: min === max ? (min || 1) : 1 };
    }
    return { min, max };
  }, [nodeMaster, regressionFlag]);

  const normalizeValue = (raw: number) => {
    if (regressionFlag !== 1) return raw; // already 0..1 for classification
    const v = Number(raw);
    if (!isFinite(v)) return 0.5;
    const { min, max } = regressionRange;
    const span = max - min;
    if (!isFinite(span) || span === 0) return 0.5;
    const norm = (v - min) / span;
    // Clamp to [0,1]
    return Math.max(0, Math.min(1, norm));
  };

  const primaryRgb = useMemo(() => {
    const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(colorConfig.color1);
    return result ? {
      r: parseInt(result[1], 16),
      g: parseInt(result[2], 16),
      b: parseInt(result[3], 16)
    } : { r: 255, g: 255, b: 255 };
  }, [colorConfig.color1]);

  // Helper function to calculate node color based on configuration and metric
  const getNodeColor = (rawValue: number) => {
    const value = normalizeValue(rawValue);

    switch (colorConfig.mode) {
      case 'solid':
        return `rgba(${primaryRgb.r}, ${primaryRgb.g}, ${primaryRgb.b}, 0.5)`; // 50% transparency
      
      case 'split':
        return {
          primary: colorConfig.color1,
          secondary: '#ffffff', // Always use white as secondary color
          splitPercentage: value * 100
        };
      
      case 'gradient':
        const transparency = 0.1 + (value * 0.8); // Varies from 0.1 to 0.9 based on normalized value
        return `rgba(${primaryRgb.r}, ${primaryRgb.g}, ${primaryRgb.b}, ${transparency})`;
      
      default:
        return '#ffffff';
    }
  };

  const childrenByParent = useMemo(() => indexChildren(nodeMaster), [nodeMaster]);

  // Build tree structure from node_master data with expand/collapse filtering
  const treeStructure = useMemo(() => {
    if (!nodeMaster || nodeMaster.length === 0) return null;

    // Find root node (node_number = 1)
    const rootNode = nodeMaster.find(node => node.node_number === 1);
    if (!rootNode) return null;

    // Build tree recursively with expand/collapse filtering
    const buildTree = (nodeData: NodeMasterData): TreeNode => {
      const isExpanded = expandedNodes.has(nodeData.node_number);
      
      let children: TreeNode[] = [];
      if (isExpanded) {
        children = (childrenByParent.get(nodeData.node_number) || []).map(buildTree);
      }

      return {
        data: nodeData,
        children: children.length > 0 ? children : undefined
      };
    };

    return buildTree(rootNode);
  }, [nodeMaster, expandedNodes, childrenByParent]);

  // Tidy-tree (Reingold-Tilford) layout: compact, and neighbouring nodes on a level
  // are always at least NODE_WIDTH + H_GAP apart centre-to-centre, so they never overlap.
  const layoutData = useMemo(() => {
    if (!treeStructure) return null;
    const root = hierarchy(treeStructure, d => d.children);
    d3Tree<TreeNode>()
      .nodeSize([NODE_WIDTH + H_GAP, LEVEL_HEIGHT])
      .separation(() => 1)(root);
    // Renderer uses x as the node's left edge.
    root.each(node => {
      node.x = (node.x ?? 0) - NODE_WIDTH / 2;
    });
    return root;
  }, [treeStructure]);

  // SVG size hugs the tree; small trees are centred instead of being stretched.
  const svgDimensions = useMemo(() => {
    if (!layoutData) return { width: 800, height: 600, offsetX: 0, offsetY: 0 };
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    layoutData.each(node => {
      if (node.x !== undefined && node.y !== undefined) {
        minX = Math.min(minX, node.x);
        maxX = Math.max(maxX, node.x);
        minY = Math.min(minY, node.y);
        maxY = Math.max(maxY, node.y);
      }
    });
    const contentWidth = maxX - minX + NODE_WIDTH;
    const contentHeight = maxY - minY + NODE_HEIGHT + 40; // room for the expand button
    const width = Math.max(1000, contentWidth + PADDING * 2);
    const height = Math.max(560, contentHeight + PADDING * 2);
    return {
      width,
      height,
      offsetX: -minX + (width - contentWidth) / 2,
      offsetY: -minY + PADDING,
    };
  }, [layoutData]);

  // Render connections between nodes with straight lines and steps
  const renderConnections = () => {
    if (!layoutData) return null;

    const connections: JSX.Element[] = [];

    layoutData.each(node => {
      if (node.children) {
        node.children.forEach(child => {
          if (node.x !== undefined && node.y !== undefined && 
              child.x !== undefined && child.y !== undefined) {
            
            const startX = node.x + svgDimensions.offsetX + NODE_WIDTH / 2; // Center of parent
            const startY = node.y + svgDimensions.offsetY + NODE_HEIGHT; // Bottom of parent
            const endX = child.x + svgDimensions.offsetX + NODE_WIDTH / 2; // Center of child
            const endY = child.y + svgDimensions.offsetY; // Top of child

            // Create stepped connection (L-shaped): below the expand button, then across, then down
            const stepY = startY + 40;
            const pathData = `M ${startX} ${startY} L ${startX} ${stepY} L ${endX} ${stepY} L ${endX} ${endY}`;

                const parentData = node.data.data;
                const childData = child.data.data;
                
                connections.push(
                  <g key={`connection-${parentData?.node_number || 'unknown'}-${childData?.node_number || 'unknown'}`}>
                    <path
                      d={pathData}
                      stroke={colorConfig.color1 === '#ffffff' ? 'hsl(0 65% 51%)' : colorConfig.color1}
                      strokeWidth="2"
                      fill="none"
                      markerEnd="url(#arrowhead)"
                    />
                  </g>
                );
          }
        });
      }
    });

    return connections;
  };

  // Render individual node
  const renderNode = (node: any) => {
    if (node.x === undefined || node.y === undefined) return null;

    // Access data from d3 hierarchy node - the actual data is nested deeper
    const nodeData = node.data?.data || node.data;
    if (!nodeData) return null;

    const isLeaf = nodeData.leaf_flag;
    // Check if this node has children in the original nodeMaster data
    const hasChildren = !isLeaf && childrenByParent.has(nodeData.node_number);
    const isExpanded = expandedNodes.has(nodeData.node_number);
    
    const eventRate = nodeData.event_rate || 0;
    const count = nodeData.count || 0;
    const eventCount = Math.round(Number(nodeData.events) || 0);
    // Format the value based on regression flag
    const displayValue = regressionFlag === 1 
      ? eventRate.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
      : formatEventRate(eventRate);
    const displayLabel = regressionFlag === 1 ? 'Average' : 'Event rate';

    const x = node.x + svgDimensions.offsetX;
    const y = node.y + svgDimensions.offsetY;
    const nodeColor = getNodeColor(eventRate);

    return (
      <g 
        key={nodeData.node_number || Math.random()}
        onContextMenu={(e) => handleNodeRightClick(e, nodeData.node_number)}
        className="cursor-context-menu"
      >
        {/* Card: 200 x 120 footprint, so connectors and the tree layout stay unchanged. */}
        <rect
          x={x} y={y} width={NODE_WIDTH} height={NODE_HEIGHT} rx={8}
          fill="#ffffff" stroke="#e2e8f0" strokeWidth={1}
          className="drop-shadow-sm"
        />

        {/* Node number on the left, with an optional label on the right. */}
        <text x={x + 14} y={y + 18} fontSize={10} fontWeight={500} fill="#94a3b8">
          {`Node ${nodeData.node_number}`}
        </text>
        {nodeData.node_label && (
          <text x={x + 186} y={y + 18} textAnchor="end" fontSize={10} fontWeight={600} fill="#800020">
            <title>{nodeData.node_label}</title>
            {truncateText(nodeData.node_label, 120, 10)}
          </text>
        )}

        {/* Variable name and the branch rule; full text stays available in native SVG tooltips. */}
        {nodeData.variable && nodeData.node_number !== 1 && (
          <text x={x + 14} y={y + 37} fontSize={14} fontWeight={700} fill="#1e293b">
            <title>{nodeData.variable}</title>
            {truncateText(String(nodeData.variable), 172, 14)}
          </text>
        )}
        {nodeData.variable && nodeData.node_number !== 1 && (() => {
          const rule = describeBranch(nodeData);
          if (!rule) return null;
          return (
            <text x={x + 14} y={y + 55} fontSize={11} fill="#334155" className="cursor-help">
              <title>{`${nodeData.variable}: ${rule}`}</title>
              {truncateText(rule, 172, 11)}
            </text>
          );
        })()}

        {/* Stats: Records | Events | Event rate (regression: Records | Average). */}
        <text x={x + 14} y={y + 76} fontSize={9} fill="#475569">Records</text>
        <text x={x + 14} y={y + 92} fontSize={12.5} fontWeight={700} fill="#1e293b">
          <title>{count.toLocaleString()}</title>
          {truncateText(count.toLocaleString(), 62, 12.5)}
        </text>
        {regressionFlag !== 1 && (
          <>
            <text x={x + 82} y={y + 76} fontSize={9} fill="#475569">Events</text>
            <text x={x + 82} y={y + 92} fontSize={12.5} fontWeight={700} fill="#1e293b">
              <title>{eventCount.toLocaleString()}</title>
              {truncateText(eventCount.toLocaleString(), 52, 12.5)}
            </text>
          </>
        )}
        <text x={x + 186} y={y + 76} textAnchor="end" fontSize={9} fill="#475569">
          {displayLabel}
        </text>
        <text x={x + 186} y={y + 92} textAnchor="end" fontSize={12.5} fontWeight={700} fill="#1e293b">
          <title>{displayValue}</title>
          {truncateText(displayValue, regressionFlag === 1 ? 100 : 52, 12.5)}
        </text>

        {/* Metric bar: grey track with the configured colour mode on top. */}
        <rect x={x + 14} y={y + 104} width={172} height={5} rx={2.5} fill="#e5e7eb" />
        {colorConfig.mode === 'split' && typeof nodeColor === 'object' ? (
          nodeColor.splitPercentage > 0 && (
            <rect
              x={x + 14} y={y + 104}
              width={Math.max(5, (nodeColor.splitPercentage / 100) * 172)} height={5} rx={2.5}
              fill={nodeColor.primary === '#ffffff' ? 'hsl(0 65% 51%)' : nodeColor.primary}
            />
          )
        ) : (
          <rect
            x={x + 14} y={y + 104} width={172} height={5} rx={2.5}
            fill={typeof nodeColor === 'string' ? nodeColor : '#ffffff'}
          />
        )}

        {/* Expand/Collapse button for parent nodes */}
        {hasChildren && (
          <g>
            {/* Button background */}
            <rect
              x={x + 85}
              y={y + 130}
              width={30}
              height={20}
              rx={4}
              ry={4}
              fill="#ffffff"
              stroke="#64748b"
              strokeWidth="1"
              className="cursor-pointer hover:fill-slate-50"
              onClick={() => onToggleNodeExpansion(nodeData.node_number)}
            />
            
            {/* Plus/Minus icon */}
            {isExpanded ? (
              <g>
                {/* Minus icon */}
                <line
                  x1={x + 94}
                  y1={y + 140}
                  x2={x + 106}
                  y2={y + 140}
                  stroke="#64748b"
                  strokeWidth="2"
                  className="cursor-pointer"
                  onClick={() => onToggleNodeExpansion(nodeData.node_number)}
                />
              </g>
            ) : (
              <g>
                {/* Plus icon */}
                <line
                  x1={x + 94}
                  y1={y + 140}
                  x2={x + 106}
                  y2={y + 140}
                  stroke="#64748b"
                  strokeWidth="2"
                  className="cursor-pointer"
                  onClick={() => onToggleNodeExpansion(nodeData.node_number)}
                />
                <line
                  x1={x + 100}
                  y1={y + 134}
                  x2={x + 100}
                  y2={y + 146}
                  stroke="#64748b"
                  strokeWidth="2"
                  className="cursor-pointer"
                  onClick={() => onToggleNodeExpansion(nodeData.node_number)}
                />
              </g>
            )}
          </g>
        )}
      </g>
    );
  };

  if (!layoutData) {
    return (
      <Card className="shadow-card border-0">
        <CardContent className="p-8 text-center">
          <div className="text-muted-foreground">
            No tree data available
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <>
      <Card className="shadow-card border-0 overflow-hidden">
        <CardContent className="p-4">
          <div className="overflow-auto bg-gradient-to-br from-background to-accent/5 rounded-lg h-[600px]">
            <svg
              width={svgDimensions.width * zoom}
              height={svgDimensions.height * zoom}
              viewBox={`0 0 ${svgDimensions.width} ${svgDimensions.height}`}
              style={{ 
                display: 'block',
                minWidth: '100%',
                minHeight: '100%'
              }}
            >
              {/* Define arrow marker */}
              <defs>
                <marker
                  id="arrowhead"
                  markerWidth="10"
                  markerHeight="7"
                  refX="9"
                  refY="3.5"
                  orient="auto"
                >
                  <polygon
                    points="0 0, 10 3.5, 0 7"
                    fill={colorConfig.color1 === '#ffffff' ? 'hsl(0 65% 51%)' : colorConfig.color1}
                  />
                </marker>
              </defs>

              {/* Render connections first (so they appear behind nodes) */}
              {renderConnections()}

              {/* Render all nodes */}
              {layoutData.descendants().map(renderNode)}
            </svg>
          </div>
        </CardContent>
      </Card>

      {/* Context Menu */}
        <TreeNodeContextMenu
          isOpen={contextMenu.isOpen}
          position={contextMenu.position}
          onClose={handleContextMenuClose}
          onAction={handleContextMenuAction}
          copiedNodeNumber={copiedNodeNumber}
          isParentNode={contextMenu.nodeNumber ? childrenByParent.has(contextMenu.nodeNumber) : false}
        />

      {/* Force Split Dialog */}
      <ForceSplitDialog
        isOpen={forceSplitDialog.isOpen}
        onClose={handleForceSplitDialogClose}
        nodeNumber={forceSplitDialog.nodeNumber || 0}
        onSplit={handleForceSplit}
      />

      {/* Edit Split Dialog */}
      <EditSplitDialog
        isOpen={editSplitDialog.isOpen}
        onClose={handleEditSplitDialogClose}
        nodeNumber={editSplitDialog.nodeNumber || 0}
        variableName={editSplitDialog.variableName}
        nodeMaster={nodeMaster}
        onSplit={handleEditSplit}
      />

      {/* Add Label Dialog */}
      <AddLabelDialog
        isOpen={addLabelDialog.isOpen}
        onClose={handleAddLabelDialogClose}
        nodeNumber={addLabelDialog.nodeNumber || 0}
        existingLabel={addLabelDialog.existingLabel}
        onLabelAdded={handleLabelAdded}
      />
    </>
  );
};

export default DecisionTreeRenderer;
