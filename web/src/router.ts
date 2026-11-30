import { useEffect, useState } from "react";

export type Route =
  | { name: "studio" }
  | { name: "traces" }
  | { name: "trace"; callId: string }
  | { name: "turnPrompts"; callId?: string; runId?: string; trialId?: string; turn: number | null }
  | { name: "prompt"; params: Record<string, string> }
  | { name: "tools" }
  | { name: "dispositions" }
  | { name: "evals" }
  | { name: "evalTrial"; runId: string; trialId: string };

const LEGACY: Record<string, string> = { studio: "/studio", outcomes: "/traces", evals: "/evals", prompts: "/prompt" };

export function parseHash(hash: string): Route {
  let h = hash.replace(/^#/, "");
  if (LEGACY[h]) h = LEGACY[h];
  if (!h.startsWith("/")) h = `/${h}`;
  const [path, query = ""] = h.split("?");
  const parts = path.split("/").filter(Boolean).map(decodeURIComponent);
  const params = Object.fromEntries(new URLSearchParams(query));
  switch (parts[0]) {
    case "traces": {
      const turn = params.turn != null && params.turn !== "" && !Number.isNaN(Number(params.turn)) ? Number(params.turn) : null;
      if (parts[1] === "eval" && parts[2] && parts[3] && parts[4] === "prompts") return { name: "turnPrompts", runId: parts[2], trialId: parts[3], turn };
      if (parts[1] && parts[1] !== "eval" && parts[2] === "prompts") return { name: "turnPrompts", callId: parts[1], turn };
      if (parts[1] === "eval" && parts[2] && parts[3]) return { name: "evalTrial", runId: parts[2], trialId: parts[3] };
      return parts[1] ? { name: "trace", callId: parts[1] } : { name: "traces" };
    }
    case "prompt":
    case "prompts":
    case "playground": // old deep links: Prompt tab + the call's Playground drawer
      return { name: "prompt", params };
    case "tools":
      return { name: "tools" };
    case "dispositions":
      return { name: "dispositions" };
    case "evals":
      return parts[1] && parts[2] ? { name: "evalTrial", runId: parts[1], trialId: parts[2] } : { name: "evals" };
    case "outcomes":
      return { name: "traces" };
    default:
      return { name: "studio" };
  }
}

export function navigate(path: string) {
  const target = path.startsWith("#") ? path : `#${path}`;
  if (window.location.hash !== target) window.location.hash = target;
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}
