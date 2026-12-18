import { Brain, Package, Sparkles, Trash2 } from "lucide-react";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { factProposalToA2uiSurface, skillProposalToA2uiSurface } from "@/a2ui/adapters";
import type { A2uiAction } from "@/a2ui/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { FactProposal, SkillInfo, SkillProposal } from "@/lib/types";

interface MemoryViewProps {
  proposals: FactProposal[];
  skillProposals: SkillProposal[];
  skills: SkillInfo[];
  facts: string[];
  actionBusy: boolean;
  onA2uiAction: (action: A2uiAction) => void;
  onUninstallSkill: (proposalId: string) => void;
}

export function MemoryView({
  proposals,
  skillProposals,
  skills,
  facts,
  actionBusy,
  onA2uiAction,
  onUninstallSkill,
}: MemoryViewProps) {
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

        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                Stage 1+ Inert Proposals
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Skill Proposals</h2>
            </div>
            <Badge tone={skillProposals.length > 0 ? "warn" : "neutral"}>{skillProposals.length}</Badge>
          </div>
          {skillProposals.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa]">
              No pending candidate skill proposals. Candidate skills stay inert outside <code className="text-xs">skills/</code> until you approve and install them.
            </Card>
          ) : (
            <div className="space-y-3">
              {skillProposals.map((item) => (
                <A2uiSurfaceRenderer
                  key={item.id}
                  surface={skillProposalToA2uiSurface(item)}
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
                Active Declarative &amp; Built-in Skills
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Installed Skills</h2>
            </div>
            <Badge>{skills.length}</Badge>
          </div>
          {skills.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa] flex items-center gap-2.5">
              <Package className="h-4 w-4 shrink-0" />
              <span>No skills installed for this realm yet.</span>
            </Card>
          ) : (
            <Card className="divide-y divide-[#292b32]">
              {skills.map((skill) => (
                <div key={skill.name} className="flex items-start justify-between gap-3 px-4 py-3 text-sm text-[#e3e5ea]">
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="font-medium">{skill.name}</span>
                      {skill.managed_proposal_id && <Badge tone="accent">approved</Badge>}
                    </div>
                    {skill.description && <p className="text-xs text-[#9aa0aa] break-words">{skill.description}</p>}
                  </div>
                  {skill.managed_proposal_id && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={actionBusy}
                      onClick={() => onUninstallSkill(skill.managed_proposal_id!)}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      <span>Uninstall</span>
                    </Button>
                  )}
                </div>
              ))}
            </Card>
          )}
        </section>
      </div>
    </div>
  );
}
