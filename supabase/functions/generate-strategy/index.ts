// POST /functions/v1/generate-strategy
// Body: { prompt: string, market: "us" | "se" | "crypto", strategy_id?: string }
//
// Sends the user's plain-text idea to Claude, which returns a rule-based
// strategy in a fixed JSON format (never code). Saves it as a new strategy,
// or updates `strategy_id` when the user refines an existing one, and asks
// GitHub Actions to backtest it right away.
//
// Secrets (supabase secrets set ...): ANTHROPIC_API_KEY (required),
// GITHUB_DISPATCH_TOKEN + GITHUB_REPO (optional, for instant backtests),
// ALLOWED_EMAILS (optional), MAX_AI_REQUESTS_PER_DAY (optional, default 30),
// ANTHROPIC_MODEL (optional, default claude-opus-5-5).
import Anthropic from "npm:@anthropic-ai/sdk@1.14.0";
import { dispatchJobs, handle, HttpError, json, userClient } from "../_shared/http.ts";
import { MARKET_NOTES, OUTPUT_SCHEMA, SYSTEM_PROMPT, toSpec } from "./prompt.ts";

const MODEL = Deno.env.get("ANTHROPIC_MODEL") ?? "claude-opus-5-5";
const MAX_PER_DAY = Number(Deno.env.get("MAX_AI_REQUESTS_PER_DAY") ?? "30");

const anthropic = new Anthropic({ apiKey: Deno.env.get("ANTHROPIC_API_KEY") });

// deno-lint-ignore no-explicit-any
type Any = any;

async function askClaude(userText: string): Promise<{ result: Any; usage: Any }> {
  const base = {
    model: MODEL,
    max_tokens: 16000,
    system: SYSTEM_PROMPT,
    output_config: { effort: Deno.env.get("ANTHROPIC_EFFORT") ?? "medium" },
    betas: ["server-side-fallback-2026-07-01"],
    fallbacks: "default",
    messages: [{ role: "user", content: userText }],
  };
  let response: Any;
  try {
    response = await anthropic.beta.messages.create({
      ...base,
      output_config: { ...base.output_config, format: { type: "json_schema", schema: OUTPUT_SCHEMA } },
    } as Any);
  } catch (err) {
    // If structured outputs reject the schema, ask for plain JSON instead.
    if (err instanceof Anthropic.BadRequestError && /schema|output_config|format/i.test(err.message)) {
      console.warn("Structured output rejected, retrying with plain JSON:", err.message);
      response = await anthropic.beta.messages.create({
        ...base,
        system: `${SYSTEM_PROMPT}\n\nReply with only one JSON object matching this JSON schema, no other text:\n${JSON.stringify(OUTPUT_SCHEMA)}`,
      } as Any);
    } else {
      throw err;
    }
  }
  if (response.stop_reason === "refusal") {
    throw new HttpError(422, "Claude declined this request. Try describing the strategy differently.");
  }
  if (response.stop_reason === "max_tokens") {
    throw new HttpError(502, "The answer was cut off. Try a shorter or simpler description.");
  }
  const text = (response.content as Any[]).filter((b) => b.type === "text").map((b) => b.text).join("");
  const start = text.indexOf("{");
  const end = text.lastIndexOf("}");
  if (start < 0 || end < start) throw new HttpError(502, "Claude did not return a strategy. Please try again.");
  try {
    return { result: JSON.parse(text.slice(start, end + 1)), usage: response.usage };
  } catch {
    throw new HttpError(502, "Claude returned something that wasn't valid JSON. Please try again.");
  }
}

Deno.serve(handle(async (req) => {
  const { supabase, user } = await userClient(req);
  const body = await req.json().catch(() => ({}));
  const prompt = String(body.prompt ?? "").trim();
  const strategyId = body.strategy_id ? String(body.strategy_id) : null;
  if (prompt.length < 5) throw new HttpError(400, "Describe the strategy in a sentence or more.");
  if (prompt.length > 4000) throw new HttpError(400, "Please keep the description under 4000 characters.");

  let existing: Any = null;
  if (strategyId) {
    const { data, error } = await supabase.from("strategies").select("*").eq("id", strategyId).single();
    if (error || !data) throw new HttpError(404, "Strategy not found.");
    existing = data;
  }
  const market = String(body.market ?? existing?.market ?? "");
  if (!MARKET_NOTES[market]) throw new HttpError(400, "Choose a market: us, se or crypto.");

  // Daily cap per user.
  const since = new Date(Date.now() - 24 * 3600 * 1000).toISOString();
  const { count } = await supabase.from("ai_requests").select("id", { count: "exact", head: true })
    .gte("created_at", since);
  if ((count ?? 0) >= MAX_PER_DAY) {
    throw new HttpError(429, `You've reached today's limit of ${MAX_PER_DAY} strategy requests. Try again tomorrow.`);
  }

  let userText = `Market: ${market}. ${MARKET_NOTES[market]}\n\n`;
  if (existing) {
    userText += `This is an existing strategy the user wants to change.\n` +
      `Original description: ${existing.prompt ?? "(none)"}\n` +
      `Current rules (JSON): ${JSON.stringify(existing.spec)}\n\n` +
      `Requested change: ${prompt}\n\nReturn the complete updated strategy. Keep everything the user did not ask to change.`;
  } else {
    userText += `The user's strategy idea:\n${prompt}`;
  }

  const { result, usage } = await askClaude(userText);
  await supabase.from("ai_requests").insert({
    user_id: user.id, kind: existing ? "revise" : "create",
    input_tokens: usage?.input_tokens ?? null, output_tokens: usage?.output_tokens ?? null,
  });
  if (result.ok === false) {
    throw new HttpError(422, result.message || "That doesn't look like an investment strategy.");
  }

  let spec;
  try {
    spec = toSpec(result.spec, market);
  } catch (err) {
    throw new HttpError(422, `Claude's strategy was incomplete: ${(err as Error).message} Please try again.`);
  }

  const fields = {
    name: String(result.name || "My strategy").slice(0, 120),
    prompt: existing ? `${existing.prompt ?? ""}\n\nChange: ${prompt}`.trim().slice(0, 8000) : prompt,
    market,
    spec,
    summary: result.summary ?? null,
    explanation: result.explanation ?? null,
    assumptions: Array.isArray(result.assumptions) ? result.assumptions : [],
    status: "pending",
    error: null,
  };

  const query = existing
    ? supabase.from("strategies").update(fields).eq("id", existing.id).select().single()
    : supabase.from("strategies").insert({ ...fields, user_id: user.id }).select().single();
  const { data: saved, error } = await query;
  if (error) {
    console.error(error);
    throw new HttpError(500, "Could not save the strategy.");
  }

  const dispatched = await dispatchJobs();
  return json({ strategy: saved, backtest_started: dispatched, note: result.message || null });
}));
