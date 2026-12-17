// Copy to config.js (or let the "Deploy web app" workflow write it from the
// SUPABASE_URL and SUPABASE_ANON_KEY repository variables).
// Both values are public by design: row level security protects the data.
// Never put the service role key or the Anthropic key here.
window.MAD_PURJO_CONFIG = {
  supabaseUrl: "https://YOUR-PROJECT.supabase.co",
  supabaseAnonKey: "YOUR-ANON-OR-PUBLISHABLE-KEY",
};
