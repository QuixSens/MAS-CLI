// Phase 0 toolchain probe: proves the built bundle loads under the server's CSP
// and reaches the API with the session cookie. Not the Phase 1 interface.
import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";

type Health = Record<string, unknown>;

function Probe() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/health", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((h: Health) => {
        setHealth(h);
        // A state-changing call the way the real UI will make them.
        return fetch("/api/ui-probe", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-WT": "1" },
          body: JSON.stringify({ loaded_at: Date.now(), ua: navigator.userAgent }),
        });
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  return (
    <main>
      <h1>Watch Tracker spike</h1>
      <p>{error ? `error: ${error}` : health ? "API reachable with session cookie" : "loading..."}</p>
      <pre>{health ? JSON.stringify(health, null, 2) : null}</pre>
    </main>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Probe />
  </StrictMode>,
);
