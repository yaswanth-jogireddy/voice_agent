import { Activity, Braces, FlaskConical, ListChecks, Radio, Wrench } from "lucide-react";
import { useState } from "react";
import { useAppConfig } from "./appConfig";
import { DispositionsView } from "./components/DispositionsView";
import { EngineDrawer, EnginePill } from "./components/EngineConfig";
import { PromptByTurn } from "./components/PromptByTurn";
import { EvalsView } from "./components/Evals";
import { PlaygroundProvider } from "./components/Playground";
import { PromptView } from "./components/PromptView";
import { ToolsView } from "./components/ToolsView";
import { Studio } from "./components/Studio";
import { CallTraceAnalyzer, EvalTrialAnalyzer } from "./components/TraceAnalyzer";
import { TracesView } from "./components/Traces";
import { Badge, cx } from "./components/ui";
import { useRoute } from "./router";

type Tab = "studio" | "traces" | "prompt" | "tools" | "dispositions" | "evals";

export default function App() {
  const { loaded, isDev, offline } = useAppConfig();
  const route = useRoute();
  const [drawer, setDrawer] = useState(false);
  const [callActive, setCallActive] = useState(false);

  // demo mode = the call (Studio) + its outcomes (Traces) only: no prompt, tools, evals or full traces
  const DEV_ONLY = new Set(["prompt", "tools", "dispositions", "evals", "evalTrial", "trace", "turnPrompts"]);
  const shown = loaded && !isDev && DEV_ONLY.has(route.name) ? (route.name === "trace" ? "traces" : "studio") : route.name;

  const tab: Tab =
    shown === "trace" || shown === "traces" || shown === "turnPrompts" ? "traces" : shown === "evalTrial" || shown === "evals" ? "evals" : shown === "prompt" ? "prompt" : shown === "tools" ? "tools" : shown === "dispositions" ? "dispositions" : "studio";

  const tabs: [Tab, string, typeof Radio][] = [
    ["studio", "Studio", Radio],
    ["traces", "Traces", Activity],
    ...(isDev
      ? ([
          ["prompt", "Prompt", Braces],
          ["tools", "Tools", Wrench],
          ["dispositions", "Dispositions", ListChecks],
          ["evals", "Evals", FlaskConical],
        ] as [Tab, string, typeof Radio][])
      : []),
  ];

  return (
    <PlaygroundProvider>
    <div className="flex h-full flex-col">
      <header className="flex min-w-0 items-center gap-2 border-b border-ink-800 px-3 py-2.5 sm:gap-4 sm:px-5">
        <a href="#/studio" className="flex shrink-0 items-center gap-2">
          <div className="grid h-7 w-7 place-items-center rounded-md border border-ink-600 text-zinc-200">
            <span className="text-[13px] font-semibold">L</span>
          </div>
          <span className="hidden text-[14px] font-semibold text-white md:inline">Lumen Voice Studio</span>
          {loaded && (
            <Badge tone={isDev ? "amber" : "slate"} className="px-1.5! text-[9.5px]! tracking-wider">
              {isDev ? "DEV" : offline ? "OFFLINE" : "DEMO"}
            </Badge>
          )}
        </a>
        <nav className="flex shrink-0 gap-0.5 rounded-xl bg-ink-900 p-1 ring-1 ring-ink-700/70 sm:mx-auto">
          {tabs.map(([k, label, Icon]) => (
            <a
              key={k}
              href={`#/${k}`}
              title={label}
              className={cx(
                "inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[13px] font-medium transition sm:px-3",
                tab === k ? "bg-ink-700 text-white" : "text-slate-400 hover:text-slate-200",
              )}
            >
              <Icon size={14} />
              <span className="hidden sm:inline">{label}</span>
              {k === "studio" && callActive && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-rose-400" />}
            </a>
          ))}
        </nav>
        <div className="ml-auto flex min-w-0 flex-1 justify-end sm:ml-0 sm:flex-none">
          <EnginePill onOpen={() => setDrawer(true)} />
        </div>
      </header>

      <main className="min-h-0 flex-1 overflow-y-auto p-3 sm:p-5">
        {/* Studio stays mounted so a live call survives tab switches */}
        <Studio visible={tab === "studio"} onActiveChange={setCallActive} />
        {shown === "traces" && <TracesView />}
        {shown === "trace" && route.name === "trace" && <CallTraceAnalyzer callId={route.callId} />}
        {shown === "turnPrompts" && route.name === "turnPrompts" && (
          <PromptByTurn key={route.callId ?? `${route.runId}/${route.trialId}`} callId={route.callId} runId={route.runId} trialId={route.trialId} turn={route.turn} />
        )}
        {shown === "prompt" && route.name === "prompt" && <PromptView params={route.params} />}
        {shown === "tools" && <ToolsView />}
        {shown === "dispositions" && <DispositionsView />}
        {shown === "evals" && <EvalsView />}
        {shown === "evalTrial" && route.name === "evalTrial" && <EvalTrialAnalyzer runId={route.runId} trialId={route.trialId} />}
      </main>

      <EngineDrawer open={drawer} onClose={() => setDrawer(false)} />
    </div>
    </PlaygroundProvider>
  );
}
