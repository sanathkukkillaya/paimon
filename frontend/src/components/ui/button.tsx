import * as React from "react";
import { cn } from "@/lib/utils";

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "danger" | "outline";
  size?: "sm" | "md" | "icon";
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = "secondary", size = "md", type = "button", ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        className={cn(
          "inline-flex items-center justify-center gap-2 rounded-xl font-medium transition-colors cursor-pointer",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#79e0c0]/70",
          "disabled:opacity-50 disabled:cursor-not-allowed",
          variant === "primary" && "bg-[#79e0c0] text-[#07221b] hover:bg-[#91ead0] font-semibold",
          variant === "secondary" && "bg-[#24262b] text-[#e3e5ea] border border-[#353841] hover:bg-[#2e3036]",
          variant === "outline" && "bg-transparent text-[#e3e5ea] border border-[#353841] hover:bg-[#24262b]",
          variant === "ghost" && "bg-transparent text-[#9aa0aa] hover:text-[#e3e5ea] hover:bg-[#24262b]",
          variant === "danger" && "bg-[#3b2022] text-[#f28b82] border border-[#6e3639] hover:bg-[#4d292b]",
          size === "sm" && "h-8 px-3 text-xs",
          size === "md" && "h-10 px-4 text-sm",
          size === "icon" && "h-9 w-9 p-0",
          className,
        )}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";
