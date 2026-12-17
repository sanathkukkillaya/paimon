/**
 * Lightweight A2UI v1.0-inspired declarative surface model & allowlisted renderer.
 *
 * Agents or trusted host adapters emit declarative component trees from a fixed
 * catalog (`Card`, `Column`, `Row`, `Text`, `Badge`, `Button`, `CodeBlock`,
 * `Divider`, `FactMeta`) bound to a surface dataModel. No arbitrary HTML or JS
 * is ever evaluated.
 */

export type A2uiValue = string | number | boolean | null | undefined;

export interface A2uiAction {
  name: string;
  context?: Record<string, unknown>;
}

export interface A2uiComponent {
  id: string;
  type:
    | "Column"
    | "Row"
    | "Card"
    | "Text"
    | "Badge"
    | "Button"
    | "CodeBlock"
    | "Divider";
  children?: string[];
  child?: string;
  text?: string;
  label?: string;
  variant?: "title" | "body" | "muted" | "mono" | "primary" | "danger" | "secondary" | "accent" | "warn";
  tone?: "neutral" | "accent" | "warn" | "danger";
  action?: A2uiAction;
  disabled?: boolean;
}

export interface A2uiSurface {
  surfaceId: string;
  catalogId: string;
  dataModel: Record<string, A2uiValue>;
  components: A2uiComponent[];
}

export function resolveBinding(value: string | undefined, dataModel: Record<string, A2uiValue>): string {
  if (!value) return "";
  if (value.startsWith("@/")) {
    const key = value.slice(2);
    const resolved = dataModel[key];
    return resolved === null || resolved === undefined ? "" : String(resolved);
  }
  return value;
}
