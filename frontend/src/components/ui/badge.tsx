import * as React from "react";
import { cn } from "@/lib/utils";

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  tone?: "neutral" | "accent" | "warn" | "danger";
}

export function Badge({ className, tone = "neutral", ...props }: BadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold tracking-wide",
        tone === "neutral" && "bg-[#24262b] text-[#9aa0aa] border border-[#353841]",
        tone === "accent" && "bg-[#193830] text-[#79e0c0] border border-[#2c6656]",
        tone === "warn" && "bg-[#382f18] text-[#fdd663] border border-[#6e5c2b]",
        tone === "danger" && "bg-[#3b2022] text-[#f28b82] border border-[#6e3639]",
        className,
      )}
      {...props}
    />
  );
}
