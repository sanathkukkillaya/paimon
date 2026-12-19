import * as React from "react";
import { RefreshCw, XCircle } from "lucide-react";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { approvalToA2uiSurface } from "@/a2ui/adapters";
import type { A2uiAction } from "@/a2ui/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { formatTime } from "@/lib/api";
import type { ApprovalItem, TaskEvent, TaskItem } from "@/lib/types";

interface ActivityViewProps {
  approvals: ApprovalItem[];
  tasks: TaskItem[];
  taskProgress: Map<string, string>;
  actionBusy: boolean;
  onA2uiAction: (action: A2uiAction) => void;
  onCancelTask: (taskId: string) => void;
  onRefresh: () => void;
  onLoadTaskEvents: (taskId: string) => Promise<TaskEvent[]>;
}

export function ActivityView({
  approvals,
  tasks,
  taskProgress,
  actionBusy,
  onA2uiAction,
  onCancelTask,
  onRefresh,
  onLoadTaskEvents,
}: ActivityViewProps) {
  const [expandedTaskId, setExpandedTaskId] = React.useState<string | null>(null);
  const [taskOutputs, setTaskOutputs] = React.useState<Record<string, string>>({});

  const sortedTasks = React.useMemo(
    () => [...tasks].sort((a, b) => b.updated_at.localeCompare(a.updated_at)).slice(0, 30),
    [tasks],
  );

  const toggleDetails = async (taskId: string) => {
    if (expandedTaskId === taskId) {
      setExpandedTaskId(null);
      return;
    }
    setExpandedTaskId(taskId);
    try {
      const events = await onLoadTaskEvents(taskId);
      const completed = events.filter((e) => e.type === "worker.completed" && e.payload?.message).at(-1);
      const failed = events
        .filter((e) => ["worker.failed", "worker.needs_attention", "worker.approval_failed"].includes(e.type))
        .at(-1);
      const canceled = events.filter((e) => e.type === "worker.canceled").at(-1);
      let output = "No completed output yet.";
      if (completed) output = String(completed.payload.message);
      else if (failed) {
        output = `Error: ${String(failed.payload?.error || failed.payload?.message || "Task failed.")}`;
      } else if (canceled) output = "Task canceled.";
      setTaskOutputs((prev) => ({ ...prev, [taskId]: output }));
    } catch {
      setTaskOutputs((prev) => ({ ...prev, [taskId]: "Could not load task events." }));
    }
  };

  const stateTone = (state: string) => {
    if (state === "complete") return "accent" as const;
    if (state === "waiting_approval" || state === "running") return "warn" as const;
    if (state === "failed" || state === "canceled" || state === "needs_attention") return "danger" as const;
    return "neutral" as const;
  };

  return (
    <div className="flex-1 overflow-y-auto px-3 sm:px-6 py-6">
      <div className="mx-auto max-w-3xl space-y-6">
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                Your Decision
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Tool Approvals</h2>
            </div>
            <Badge tone={approvals.length > 0 ? "warn" : "neutral"}>{approvals.length}</Badge>
          </div>
          {approvals.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa]">No pending tool approvals.</Card>
          ) : (
            <div className="space-y-3">
              {approvals.map((item) => (
                <A2uiSurfaceRenderer
                  key={item.approval_id}
                  surface={approvalToA2uiSurface(item)}
                  busy={actionBusy}
                  onAction={onA2uiAction}
                />
              ))}
            </div>
          )}
        </section>

        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                Recent Activity
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Task Ledger</h2>
            </div>
            <Button size="sm" variant="outline" onClick={onRefresh}>
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Refresh</span>
            </Button>
          </div>

          {sortedTasks.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa]">No tasks recorded yet.</Card>
          ) : (
            <div className="space-y-2.5">
              {sortedTasks.map((task) => {
                const progress = taskProgress.get(task.task_id);
                const expanded = expandedTaskId === task.task_id;
                return (
                  <Card
                    key={task.task_id}
                    className="p-4 space-y-2 hover:border-[#494e5a] transition-colors cursor-pointer"
                    onClick={() => toggleDetails(task.task_id)}
                  >
                      <div className="flex items-start justify-between gap-3">
                        <h3 className="text-sm font-medium text-[#e3e5ea] break-words">
                          {task.title || task.task_id}
                        </h3>
                        <div className="flex items-center gap-1.5 shrink-0">
                          {task.cross_realm && task.executing_realm && (
                            <Badge tone="warn">
                              ran in {task.executing_label || task.executing_realm}
                            </Badge>
                          )}
                          <Badge tone={stateTone(task.state)}>{task.state.replaceAll("_", " ")}</Badge>
                        </div>
                      </div>
                      <p className="text-xs text-[#9aa0aa]">
                        {task.cross_realm && task.executing_realm
                          ? `home: ${task.realm} -> executed in: ${task.executing_realm}`
                          : task.realm}{" "}
                        · {formatTime(task.updated_at)}
                      </p>
                    {task.state === "running" && (
                      <div className="flex items-center justify-between gap-2 pt-1">
                        <span className="text-xs text-[#79e0c0]">{progress || "Running…"}</span>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={(e) => {
                            e.stopPropagation();
                            onCancelTask(task.task_id);
                          }}
                        >
                          <XCircle className="h-3.5 w-3.5" />
                          <span>Cancel</span>
                        </Button>
                      </div>
                    )}
                    {expanded && taskOutputs[task.task_id] && (
                      <pre className="mt-2 rounded-xl border border-[#2c2f37] bg-[#131314] p-3 text-xs text-[#c4c7cf] whitespace-pre-wrap break-words font-sans">
                        {taskOutputs[task.task_id]}
                      </pre>
                    )}
                  </Card>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
