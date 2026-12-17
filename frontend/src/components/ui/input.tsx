import * as React from "react";
import { cn } from "@/lib/utils";

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        "w-full rounded-xl border border-[#353841] bg-[#131314] px-3.5 py-2.5 text-sm text-[#e3e5ea]",
        "placeholder:text-[#727782] focus:outline-none focus:ring-2 focus:ring-[#79e0c0]/60",
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = "Input";
