import * as React from "react";
import { Bell, CheckCircle2, Play, Plus, XCircle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatTime } from "@/lib/api";
import type { ReminderItem } from "@/lib/types";

interface RemindersViewProps {
  reminders: ReminderItem[];
  busy: boolean;
  onCreateReminder: (payload: {
    title: string;
    due_at: string;
    message: string;
    recurrence: string;
  }) => Promise<void>;
  onCompleteReminder: (id: string) => void;
  onDismissReminder: (id: string) => void;
  onRunDue: () => void;
}

export function RemindersView({
  reminders,
  busy,
  onCreateReminder,
  onCompleteReminder,
  onDismissReminder,
  onRunDue,
}: RemindersViewProps) {
  const [title, setTitle] = React.useState("");
  const [dueAt, setDueAt] = React.useState("+30m");
  const [message, setMessage] = React.useState("");
  const [recurrence, setRecurrence] = React.useState("none");
  const [formError, setFormError] = React.useState("");

  const dueCount = reminders.filter((r) => r.due).length;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError("");
    const trimmedTitle = title.trim();
    const trimmedDue = dueAt.trim();
    if (!trimmedTitle || !trimmedDue) {
      setFormError("Title and due time are required.");
      return;
    }
    try {
      await onCreateReminder({
        title: trimmedTitle,
        due_at: trimmedDue,
        message: message.trim(),
        recurrence,
      });
      setTitle("");
      setMessage("");
      setDueAt("+30m");
      setRecurrence("none");
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Could not add reminder");
    }
  };

  return (
    <div className="flex-1 overflow-y-auto px-3 sm:px-6 py-6">
      <div className="mx-auto max-w-3xl space-y-6">
        <section className="space-y-3">
          <div>
            <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
              Realm-Local Schedule
            </p>
            <h2 className="text-lg font-semibold text-[#e3e5ea]">New Reminder</h2>
          </div>
          <Card className="p-4">
            <form onSubmit={handleSubmit} className="space-y-3">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Reminder title (e.g. Standup)"
                  aria-label="Reminder title"
                  maxLength={200}
                />
                <Input
                  value={dueAt}
                  onChange={(e) => setDueAt(e.target.value)}
                  placeholder="+30m, +2h, or 2026-12-20T09:00:00Z"
                  aria-label="Due time"
                  maxLength={64}
                />
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <Input
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                  placeholder="Optional details"
                  aria-label="Reminder details"
                  className="sm:col-span-2"
                  maxLength={1000}
                />
                <select
                  value={recurrence}
                  onChange={(e) => setRecurrence(e.target.value)}
                  aria-label="Recurrence"
                  className="h-10 rounded-xl border border-[#353841] bg-[#131314] px-3 text-sm text-[#e3e5ea] focus:outline-none focus:border-[#79e0c0]"
                >
                  <option value="none">One-time</option>
                  <option value="daily">Daily</option>
                  <option value="weekdays">Weekdays</option>
                  <option value="weekly">Weekly</option>
                </select>
              </div>
              {formError && <p className="text-xs text-[#f28b82]">{formError}</p>}
              <div className="flex justify-end">
                <Button type="submit" variant="primary" size="sm" disabled={busy}>
                  <Plus className="h-3.5 w-3.5" />
                  <span>Add reminder</span>
                </Button>
              </div>
            </form>
          </Card>
        </section>

        <section className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                Active Reminders
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Upcoming, Due &amp; Triggered</h2>
            </div>
            <div className="flex items-center gap-2">
              {dueCount > 0 && <Badge tone="warn">{dueCount} due</Badge>}
              <Button size="sm" variant="outline" onClick={onRunDue} disabled={busy || dueCount === 0}>
                <Play className="h-3.5 w-3.5" />
                <span>Run due</span>
              </Button>
            </div>
          </div>

          {reminders.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa] flex items-center gap-2.5">
              <Bell className="h-4 w-4 shrink-0" />
              <span>No active reminders for this realm.</span>
            </Card>
          ) : (
            <div className="space-y-2.5">
              {reminders.map((item) => (
                <Card key={item.id} className="p-4 space-y-2">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <h3 className="text-sm font-medium text-[#e3e5ea] break-words">{item.title}</h3>
                      {item.message && (
                        <p className="text-xs text-[#c4c7cf] mt-1 break-words">{item.message}</p>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      {item.status === "triggered" ? (
                        <Badge tone="warn">Triggered</Badge>
                      ) : item.due ? (
                        <Badge tone="warn">Due</Badge>
                      ) : null}
                      {item.recurrence !== "none" && <Badge tone="accent">{item.recurrence}</Badge>}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <span className="text-xs text-[#9aa0aa]">
                      Due {formatTime(item.due_at)}
                    </span>
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={busy}
                        onClick={() => onCompleteReminder(item.id)}
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        <span>Complete</span>
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busy}
                        onClick={() => onDismissReminder(item.id)}
                      >
                        <XCircle className="h-3.5 w-3.5" />
                        <span>Dismiss</span>
                      </Button>
                    </div>
                  </div>
                </Card>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
