/**
 * ---
 * name: triangulate
 * description: Run a config-driven triangulate research loop unattended
 * when_to_use: When a research.example.json or YAML config should run without mid-run questions
 * phase: Scope -- Load the config and create the run folder
 * phase: Sweep -- First search, fetch, and social pass
 * phase: Research -- Evidence, counter, and pulse researchers in parallel
 * phase: Verify -- Quote check, then verifier subagents in standard and deep modes
 * phase: Synthesize -- Brief, tri verify, and deliver
 * ---
 */

const LENS_SPECS = {
  evidence: ["researcher-evidence.md", "Evidence/research"],
  counter: ["researcher-counter.md", "Counter/research"],
  pulse: ["researcher-pulse.md", "Pulse/research"],
};
const DEFAULT_LENSES = ["evidence", "counter", "pulse"];

function selectedLenses(config, scoped) {
  const fromArgs = config && typeof config === "object" ? config.lenses : null;
  const fromScoped = scoped?.structured?.lenses;
  const raw =
    (Array.isArray(fromArgs) && fromArgs.length ? fromArgs : null) ??
    (Array.isArray(fromScoped) && fromScoped.length ? fromScoped : null) ??
    DEFAULT_LENSES;
  const lenses = raw.filter((role) => LENS_SPECS[role]);
  return lenses.length ? lenses : DEFAULT_LENSES;
}

function splitClaimIds(ids, parts) {
  if (!ids.length || parts <= 1) {
    return [ids];
  }
  const mid = Math.ceil(ids.length / parts);
  return [ids.slice(0, mid), ids.slice(mid)].filter((part) => part.length);
}

export default async function triangulate(args) {
  const config = args?.config ?? args?.query ?? "research.example.json";
  const skill = "skills/triangulate";
  const scopePrompt =
    `You are running the triangulate skill unattended. Read ${skill}/SKILL.md and follow it exactly. ` +
    `Config path: ${config}. Run python3 ${skill}/scripts/tri.py run ${config} and keep the printed run folder. ` +
    `Do not ask clarifying questions. Use scope from the config. Mark phase scoped. ` +
    `Then complete the first sweep in SKILL.md (search, fetch, last30days in the background). Mark phase swept. ` +
    `Read <run>/config.json and return JSON with keys run, question, mode, lenses.`;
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
          lenses: { type: "array", items: { type: "string" } },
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
  const lenses = selectedLenses(config, scoped);

  const researched = await Promise.all(
    lenses.map((role) => {
      const [spec, label] = LENS_SPECS[role];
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

  const checkPrompt =
    `You are preparing verification for an unattended triangulate run. ` +
    `tri = python3 ${skill}/scripts/tri.py. run = ${run}. ` +
    `Run tri claims ${run}, then tri check ${run}, then tri mark ${run} checked. ` +
    `Read ${run}/claims.jsonl and ${run}/check.jsonl. ` +
    `Return JSON with keys key_ids (importance=key claim ids) and flagged_ids (claims with a non-empty flag).`;
  const checked = await host
    .agent(checkPrompt, {
      label: "Check/claims",
      schema: {
        type: "object",
        properties: {
          key_ids: { type: "array", items: { type: "string" } },
          flagged_ids: { type: "array", items: { type: "string" } },
        },
      },
    })
    .wait();
  if (checked.status !== "completed") {
    return `triangulate check failed: ${checked.status}`;
  }

  if (mode === "standard" || mode === "deep") {
    const keyIds = checked.structured?.key_ids ?? [];
    const flaggedIds = checked.structured?.flagged_ids ?? [];
    const claimIds = [...new Set([...keyIds, ...flaggedIds])];
    const verifierCount = mode === "deep" ? 2 : 1;
    const batches = splitClaimIds(claimIds, verifierCount);
    const verified = await Promise.all(
      batches.map((ids, index) => {
        const verifierId = `v${index + 1}`;
        const idList = ids.length ? ids.join(", ") : "every key claim, every flagged claim, and every number";
        const prompt =
          `Read ${skill}/references/verifier.md and follow it exactly. ` +
          `tri = python3 ${skill}/scripts/tri.py. run = ${run}. Your id: ${verifierId}. ` +
          `Claim ids: ${idList}. Question: ${question}. Mode: ${mode}. ` +
          `Write verdicts to ${run}/verdicts/${verifierId}.jsonl.`;
        return host.agent(prompt, { label: `Verify/${verifierId}` }).wait();
      }),
    );
    const verifierFailed = verified.filter((note) => note.status !== "completed");
    if (verifierFailed.length) {
      return `triangulate verifiers failed: ${verifierFailed.map((n) => n.status).join(", ")}`;
    }
  }

  const synth =
    `Read ${skill}/references/synthesizer.md and follow it exactly. ` +
    `tri = python3 ${skill}/scripts/tri.py. run = ${run}. Question: ${question}. Mode: ${mode}. ` +
    `Claims are already merged and checked. Verdicts, if required, are in ${run}/verdicts/. ` +
    `Write brief.md, run tri verify, then tri deliver if a target is configured. ` +
    `Do not ask clarifying questions. Return the verify line and the delivery path.`;
  const report = await host.agent(synth, { label: "Synthesize/brief" }).wait();
  if (report.status !== "completed") {
    return `triangulate synthesizer failed: ${report.status}`;
  }
  if (!report.text) {
    return "triangulate synthesizer failed: empty report";
  }
  return report.text;
}
