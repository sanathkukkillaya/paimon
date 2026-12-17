import * as React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Check, Copy } from "lucide-react";

function CodeBlockWithCopy({ className, children }: { className?: string; children?: React.ReactNode }) {
  const [copied, setCopied] = React.useState(false);
  const text = String(children ?? "").replace(/\n$/, "");
  const isInline = !className && !text.includes("\n");

  if (isInline) {
    return (
      <code className="rounded-md bg-[#24262b] px-1.5 py-0.5 font-mono text-[12.5px] text-[#a8e6cf]">
        {children}
      </code>
    );
  }

  const lang = className?.replace(/^language-/, "") || "text";
  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard unavailable on non-HTTPS origin
    }
  };

  return (
    <div className="my-2.5 overflow-hidden rounded-xl border border-[#353841] bg-[#131314]">
      <div className="flex items-center justify-between border-b border-[#292b32] bg-[#1b1c1f] px-3 py-1.5 text-[11px] text-[#9aa0aa]">
        <span className="font-mono uppercase tracking-wider">{lang}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[#9aa0aa] hover:bg-[#24262b] hover:text-[#e3e5ea] cursor-pointer"
        >
          {copied ? <Check className="h-3 w-3 text-[#79e0c0]" /> : <Copy className="h-3 w-3" />}
          <span>{copied ? "Copied" : "Copy"}</span>
        </button>
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-xs leading-relaxed text-[#e3e5ea]">
        <code>{text}</code>
      </pre>
    </div>
  );
}

export function MarkdownMessage({ content }: { content: string }) {
  return (
    <div className="prose-paimon text-sm leading-relaxed text-[#e3e5ea] break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          p: ({ children }) => <p className="mb-2.5 last:mb-0">{children}</p>,
          ul: ({ children }) => <ul className="mb-2.5 list-disc pl-5 space-y-1 last:mb-0">{children}</ul>,
          ol: ({ children }) => <ol className="mb-2.5 list-decimal pl-5 space-y-1 last:mb-0">{children}</ol>,
          li: ({ children }) => <li className="leading-relaxed">{children}</li>,
          h1: ({ children }) => <h3 className="text-base font-semibold text-[#ffffff] mt-3 mb-1.5">{children}</h3>,
          h2: ({ children }) => <h4 className="text-sm font-semibold text-[#ffffff] mt-2.5 mb-1">{children}</h4>,
          h3: ({ children }) => <h5 className="text-sm font-medium text-[#ffffff] mt-2 mb-1">{children}</h5>,
          blockquote: ({ children }) => (
            <blockquote className="border-l-2 border-[#79e0c0]/50 pl-3 italic text-[#9aa0aa] my-2">
              {children}
            </blockquote>
          ),
          a: ({ href, children }) => {
            const safeHref = href && /^https?:\/\//i.test(href) ? href : undefined;
            if (!safeHref) return <span>{children}</span>;
            return (
              <a
                href={safeHref}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[#79e0c0] underline decoration-[#79e0c0]/50 underline-offset-2 hover:text-[#9ef0d6]"
              >
                {children}
              </a>
            );
          },
          code: ({ className, children }) => (
            <CodeBlockWithCopy className={className}>{children}</CodeBlockWithCopy>
          ),
          table: ({ children }) => (
            <div className="my-2.5 overflow-x-auto rounded-xl border border-[#353841]">
              <table className="w-full border-collapse text-left text-xs">{children}</table>
            </div>
          ),
          th: ({ children }) => (
            <th className="border-b border-[#353841] bg-[#24262b] px-3 py-2 font-semibold text-[#e3e5ea]">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="border-b border-[#292b32] px-3 py-2 text-[#c4c7cf]">{children}</td>
          ),
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
