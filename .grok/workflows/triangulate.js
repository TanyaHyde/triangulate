/**
 * ---
 * name: triangulate
 * description: Run a config-driven triangulate research loop unattended
 * when_to_use: When a research.example.json or YAML config should run without mid-run questions
 * phase: Scope -- Load the config and create the run folder
 * phase: Sweep -- First search, fetch, and social pass
 * phase: Research -- Evidence, counter, and pulse researchers in parallel
 * phase: Synthesize -- Merge, check, verify, brief, and deliver
 * ---
 */

export default async function triangulate(args) {
  const config = args?.config ?? args?.query ?? "research.example.json";
  const skill = "skills/triangulate";
  const scopePrompt =
    `You are running the triangulate skill unattended. Read ${skill}/SKILL.md and follow it exactly. ` +
    `Config path: ${config}. Run python3 ${skill}/scripts/tri.py run ${config} and keep the printed run folder. ` +
    `Do not ask clarifying questions. Use scope from the config. Mark phase scoped. ` +
    `Then complete the first sweep in SKILL.md (search, fetch, last30days in the background). Mark phase swept. ` +
    `Return JSON with keys run, question, mode.`;
  const scoped = await host
    .agent(scopePrompt, {
      label: "Scope/sweep",
      schema: {
        type: "object",
        required: ["run"],
        properties: {
          run: { type: "string" },
          question: { type: "string" },
          mode: { type: "string" },
        },
      },
    })
    .wait();
  if (scoped.status !== "completed") {
    return `triangulate scope failed: ${scoped.status}`;
  }
  const run = scoped.structured?.run ?? "";
  const question = scoped.structured?.question ?? "";
  const mode = scoped.structured?.mode ?? "standard";

  const lenses = [
    ["evidence", "researcher-evidence.md", "Evidence/research"],
    ["counter", "researcher-counter.md", "Counter/research"],
    ["pulse", "researcher-pulse.md", "Pulse/research"],
  ];
  const researched = await Promise.all(
    lenses.map(([role, spec, label]) => {
      const prompt =
        `Read ${skill}/references/${spec} and follow it exactly. ` +
        `tri = python3 ${skill}/scripts/tri.py. run = ${run}. Role: ${role}. ` +
        `Question: ${question}. Mode: ${mode}. Write claims/${role}.jsonl and coverage/${role}.md.`;
      return host.agent(prompt, { label }).wait();
    }),
  );
  const failed = researched.filter((note) => note.status !== "completed");
  if (failed.length) {
    return `triangulate researchers failed: ${failed.map((n) => n.status).join(", ")}`;
  }

  const synth =
    `Read ${skill}/references/synthesizer.md and follow it exactly. ` +
    `tri = python3 ${skill}/scripts/tri.py. run = ${run}. Question: ${question}. Mode: ${mode}. ` +
    `Merge the three lenses, run tri check, write brief.md, run tri verify, then tri deliver if a target is configured. ` +
    `Do not ask clarifying questions. Return the verify line and the delivery path.`;
  const report = await host.agent(synth, { label: "Synthesize/brief" }).wait();
  return report.text;
}
