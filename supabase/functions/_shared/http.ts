// Small helpers shared by the Edge Functions.
import { createClient, type SupabaseClient, type User } from "npm:@supabase/supabase-js@2.45.4";

export const corsHeaders = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...corsHeaders, "Content-Type": "application/json" },
  });
}

export class HttpError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/** A Supabase client acting as the signed-in user (so row level security applies). */
export async function userClient(req: Request): Promise<{ supabase: SupabaseClient; user: User }> {
  const auth = req.headers.get("Authorization") ?? "";
  if (!auth.startsWith("Bearer ")) throw new HttpError(401, "Please sign in.");
  const supabase = createClient(
    Deno.env.get("SUPABASE_URL")!,
    Deno.env.get("SUPABASE_ANON_KEY")!,
    { global: { headers: { Authorization: auth } }, auth: { persistSession: false } },
  );
  const { data, error } = await supabase.auth.getUser(auth.slice("Bearer ".length));
  if (error || !data.user) throw new HttpError(401, "Your session has expired. Please sign in again.");

  // Optional allow-list, so strangers who sign up can't spend your Claude credits.
  const allowed = (Deno.env.get("ALLOWED_EMAILS") ?? "")
    .split(",").map((e) => e.trim().toLowerCase()).filter(Boolean);
  if (allowed.length && !allowed.includes((data.user.email ?? "").toLowerCase())) {
    throw new HttpError(403, "This account is not allowed to use the app.");
  }
  return { supabase, user: data.user };
}

/**
 * Ask GitHub Actions to run the app jobs now (backtest new strategies, start
 * new paper portfolios). Needs GITHUB_DISPATCH_TOKEN and GITHUB_REPO; without
 * them the scheduled runs pick the work up later.
 */
export async function dispatchJobs(): Promise<boolean> {
  const token = Deno.env.get("GITHUB_DISPATCH_TOKEN");
  const repo = Deno.env.get("GITHUB_REPO");
  if (!token || !repo) return false;
  const ref = Deno.env.get("GITHUB_REF") ?? "main";
  const res = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/app-jobs.yml/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "mad-purjo-app",
    },
    body: JSON.stringify({ ref, inputs: { mode: "process" } }),
  });
  if (!res.ok) {
    console.error("GitHub dispatch failed", res.status, await res.text());
    return false;
  }
  return true;
}

export function handle(fn: (req: Request) => Promise<Response>) {
  return async (req: Request): Promise<Response> => {
    if (req.method === "OPTIONS") return new Response("ok", { headers: corsHeaders });
    if (req.method !== "POST") return json({ error: "Use POST." }, 405);
    try {
      return await fn(req);
    } catch (err) {
      if (err instanceof HttpError) return json({ error: err.message }, err.status);
      console.error(err);
      return json({ error: "Something went wrong. Please try again." }, 500);
    }
  };
}
