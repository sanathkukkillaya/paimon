import type { ApprovalItem, FactProposal } from "@/lib/types";
import { formatTime } from "@/lib/api";
import type { A2uiSurface } from "./types";

export const PAIMON_A2UI_CATALOG_ID = "https://paimon.local/a2ui/v1/core";

export function approvalToA2uiSurface(item: ApprovalItem): A2uiSurface {
  const argsJson = JSON.stringify(item.args ?? {}, null, 2);
  const parsedExpiry = item.expires_at ? Date.parse(String(item.expires_at)) : Number.NaN;
  const isExpired = Boolean(item.expired) || (Number.isFinite(parsedExpiry) && parsedExpiry <= Date.now());
  const expiresLabel = item.expires_at
    ? isExpired
      ? `Expired ${formatTime(item.expires_at)} — dismiss to close`
      : `Expires ${formatTime(item.expires_at)}`
    : "";
  const actionIds = isExpired ? ["btn-dismiss"] : ["btn-approve", "btn-reject"];

  return {
    surfaceId: `approval:${item.approval_id}`,
    catalogId: PAIMON_A2UI_CATALOG_ID,
    dataModel: {
      approval_id: item.approval_id,
      task_id: item.task_id || "",
      tool: item.tool,
      risk: item.risk || "approval_required",
      summary: item.summary || `${item.tool} needs approval`,
      args: argsJson,
      expires: expiresLabel,
    },
    components: [
      { id: "root", type: "Card", children: ["header", "summary", "args", "meta", "actions"] },
      { id: "header", type: "Row", children: ["badge", "tool-label"] },
      {
        id: "badge",
        type: "Badge",
        text: isExpired ? "Approval Expired" : "Approval Required",
        tone: isExpired ? "danger" : "warn",
      },
      { id: "tool-label", type: "Text", text: "@/tool", variant: "mono" },
      { id: "summary", type: "Text", text: "@/summary", variant: "title" },
      { id: "args", type: "CodeBlock", text: "@/args" },
      { id: "meta", type: "Text", text: "@/expires", variant: "muted" },
      { id: "actions", type: "Row", children: actionIds },
      ...(isExpired
        ? [
            {
              id: "btn-dismiss",
              type: "Button" as const,
              label: "Dismiss expired request",
              variant: "secondary" as const,
              action: {
                name: "approval.decide",
                context: { approval_id: item.approval_id, task_id: item.task_id, approved: false },
              },
            },
          ]
        : [
            {
              id: "btn-approve",
              type: "Button" as const,
              label: "Approve",
              variant: "primary" as const,
              action: {
                name: "approval.decide",
                context: { approval_id: item.approval_id, task_id: item.task_id, approved: true },
              },
            },
            {
              id: "btn-reject",
              type: "Button" as const,
              label: "Reject",
              variant: "danger" as const,
              action: {
                name: "approval.decide",
                context: { approval_id: item.approval_id, task_id: item.task_id, approved: false },
              },
            },
          ]),
    ],
  };
}

export function factProposalToA2uiSurface(item: FactProposal): A2uiSurface {
  const isForget = item.action === "forget";
  const metaParts: string[] = [];
  if (item.source) metaParts.push(`source: ${item.source}`);
  if (item.proposed_at) metaParts.push(formatTime(item.proposed_at));
  return {
    surfaceId: `proposal:${item.id}`,
    catalogId: PAIMON_A2UI_CATALOG_ID,
    dataModel: {
      id: item.id,
      badge: isForget ? "Forget fact" : "Remember fact",
      text: item.text,
      meta: metaParts.join(" · "),
    },
    components: [
      { id: "root", type: "Card", children: ["header", "fact-text", "meta", "actions"] },
      { id: "header", type: "Row", children: ["badge"] },
      { id: "badge", type: "Badge", text: "@/badge", tone: isForget ? "danger" : "accent" },
      { id: "fact-text", type: "Text", text: "@/text", variant: "title" },
      { id: "meta", type: "Text", text: "@/meta", variant: "muted" },
      { id: "actions", type: "Row", children: ["btn-approve", "btn-reject"] },
      {
        id: "btn-approve",
        type: "Button",
        label: "Approve",
        variant: "primary",
        action: { name: "proposal.decide", context: { id: item.id, approved: true } },
      },
      {
        id: "btn-reject",
        type: "Button",
        label: "Reject",
        variant: "danger",
        action: { name: "proposal.decide", context: { id: item.id, approved: false } },
      },
    ],
  };
}
