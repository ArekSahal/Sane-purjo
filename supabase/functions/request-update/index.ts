// POST /functions/v1/request-update
// Starts the app jobs on GitHub Actions now, e.g. right after a paper
// portfolio is created, instead of waiting for the next scheduled run.
import { dispatchJobs, handle, json, userClient } from "../_shared/http.ts";

Deno.serve(handle(async (req) => {
  await userClient(req);
  const dispatched = await dispatchJobs();
  return json({ dispatched });
}));
