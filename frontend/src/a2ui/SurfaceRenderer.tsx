import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { resolveBinding, type A2uiAction, type A2uiComponent, type A2uiSurface } from "./types";

interface A2uiSurfaceProps {
  surface: A2uiSurface;
  busy?: boolean;
  onAction: (action: A2uiAction) => void;
}

export function A2uiSurfaceRenderer({ surface, busy = false, onAction }: A2uiSurfaceProps) {
  const byId = React.useMemo(() => {
    const map = new Map<string, A2uiComponent>();
    for (const comp of surface.components) {
      map.set(comp.id, comp);
    }
    return map;
  }, [surface.components]);

  const renderNode = (id: string): React.ReactNode => {
    const comp = byId.get(id);
    if (!comp) return null;
    const childNodes = (comp.children || []).map((cid) => (
      <React.Fragment key={cid}>{renderNode(cid)}</React.Fragment>
    ));
    const singleChild = comp.child ? renderNode(comp.child) : null;

    switch (comp.type) {
      case "Card":
        return (
          <Card className="p-4 space-y-2.5 bg-[#1b1c1f]/95 border-[#353841]">
            {childNodes}
            {singleChild}
          </Card>
        );
      case "Column":
        return (
          <div className="flex flex-col gap-2">
            {childNodes}
            {singleChild}
          </div>
        );
      case "Row":
        return (
          <div className="flex flex-wrap items-center gap-2">
            {childNodes}
            {singleChild}
          </div>
        );
      case "Badge": {
        const text = resolveBinding(comp.text, surface.dataModel);
        if (!text) return null;
        return <Badge tone={comp.tone || "neutral"}>{text}</Badge>;
      }
      case "Text": {
        const text = resolveBinding(comp.text, surface.dataModel);
        if (!text) return null;
        if (comp.variant === "title") {
          return <p className="text-sm font-medium text-[#e3e5ea] break-words">{text}</p>;
        }
        if (comp.variant === "mono") {
          return <code className="text-xs font-mono text-[#79e0c0] bg-[#131314] px-2 py-0.5 rounded-md">{text}</code>;
        }
        if (comp.variant === "muted") {
          return <p className="text-xs text-[#9aa0aa]">{text}</p>;
        }
        return <p className="text-sm text-[#e3e5ea] break-words">{text}</p>;
      }
      case "CodeBlock": {
        const text = resolveBinding(comp.text, surface.dataModel);
        if (!text || text === "{}") return null;
        return (
          <pre className="text-xs font-mono text-[#c4c7cf] bg-[#131314] border border-[#2c2f37] rounded-xl p-2.5 overflow-x-auto max-h-40">
            <code>{text}</code>
          </pre>
        );
      }
      case "Divider":
        return <hr className="border-t border-[#353841] my-1" />;
      case "Button": {
        const label = resolveBinding(comp.label, surface.dataModel);
        const variant = comp.variant === "primary" ? "primary" : comp.variant === "danger" ? "danger" : "secondary";
        return (
          <Button
            size="sm"
            variant={variant}
            disabled={busy || comp.disabled}
            className="flex-1 min-w-[96px]"
            onClick={() => comp.action && onAction(comp.action)}
          >
            {label}
          </Button>
        );
      }
      default:
        return null;
    }
  };

  return <div data-a2ui-surface={surface.surfaceId}>{renderNode("root")}</div>;
}
