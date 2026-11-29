import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { ExecutionNodeCard } from "./ExecutionNodeCard";
import type { TaskStatus } from "./StatusBadge";
import type { ExecutionNodeItem } from "../types/execution";

export type SupervisorFlowNodeData = {
  node: ExecutionNodeItem;
  taskStatus?: TaskStatus;
  disableActivePulse?: boolean;
};

export type SupervisorFlowNode = Node<SupervisorFlowNodeData, "supervisor">;

export function SupervisorNode({
  data,
  selected,
}: NodeProps<SupervisorFlowNode>) {
  return (
    <div className="relative">
      <ExecutionNodeCard
        node={data.node}
        taskStatus={data.taskStatus}
        selected={Boolean(selected)}
        disableActivePulse={Boolean(data.disableActivePulse)}
      />
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={false}
        className="!h-2 !w-2 !border !border-border-interactive !bg-surface-2"
      />
    </div>
  );
}
