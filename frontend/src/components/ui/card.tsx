import * as React from "react";
import { cn } from "@/lib/utils";

export function Card({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        "rounded-2xl border border-[#353841] bg-[#1b1c1f] text-[#e3e5ea] shadow-sm",
        className,
      )}
      {...props}
    />
  );
}
