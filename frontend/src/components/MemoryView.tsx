import { Brain, Sparkles } from "lucide-react";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { factProposalToA2uiSurface } from "@/a2ui/adapters";
import type { A2uiAction } from "@/a2ui/types";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import type { FactProposal } from "@/lib/types";

interface MemoryViewProps {
  proposals: FactProposal[];
  facts: string[];
  actionBusy: boolean;
  onA2uiAction: (action: A2uiAction) => void;
}

export function MemoryView({ proposals, facts, actionBusy, onA2uiAction }: MemoryViewProps) {
  return (
    <div className="flex-1 overflow-y-auto px-3 sm:px-6 py-6">
      <div className="mx-auto max-w-3xl space-y-6">
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                Human Review
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Fact Proposals</h2>
            </div>
            <Badge tone={proposals.length > 0 ? "accent" : "neutral"}>{proposals.length}</Badge>
          </div>
          {proposals.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa]">
              No pending fact proposals. When Paimon asks to remember or forget something about you, it waits here for your approval.
            </Card>
          ) : (
            <div className="space-y-3">
              {proposals.map((item) => (
                <A2uiSurfaceRenderer
                  key={item.id}
                  surface={factProposalToA2uiSurface(item)}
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
                Durable Realm Memory
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Known Facts</h2>
            </div>
            <Badge>{facts.length}</Badge>
          </div>
          {facts.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa] flex items-center gap-2.5">
              <Brain className="h-4 w-4 shrink-0" />
              <span>No approved facts saved for this realm yet.</span>
            </Card>
          ) : (
            <Card className="divide-y divide-[#292b32]">
              {facts.map((fact, index) => (
                <div key={`${index}-${fact.slice(0, 20)}`} className="flex items-start gap-3 px-4 py-3 text-sm text-[#e3e5ea]">
                  <Sparkles className="h-4 w-4 text-[#79e0c0] shrink-0 mt-0.5" />
                  <span className="break-words">{fact}</span>
                </div>
              ))}
            </Card>
          )}
        </section>
      </div>
    </div>
  );
}
