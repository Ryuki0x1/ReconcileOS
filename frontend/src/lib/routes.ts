export type RoutePath = "/workbench" | "/policy" | "/evals";

export const PRIMARY_ROUTES: { path: RoutePath; label: string }[] = [
  { path: "/workbench", label: "Workbench" },
  { path: "/policy", label: "Tenant policy" },
  { path: "/evals", label: "Eval & guardrails" },
];

export function isRoutePath(value: string): value is RoutePath {
  return value === "/workbench" || value === "/policy" || value === "/evals";
}
