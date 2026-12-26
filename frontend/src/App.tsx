import { useEffect, useState } from "react";
import { fetchHealth, type HealthResponse } from "./api/client";

export function App() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchHealth()
      .then(setHealth)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Backend unreachable"));
  }, []);

  return (
    <main className="container">
      <h1>AI Customer Support Platform</h1>
      <p className="subtitle">
        Evidence-grounded AI support, hybrid LLM routing, ticketing, and human handoff.
      </p>
      <section className="card">
        <h2>Backend Status</h2>
        {health && (
          <ul>
            <li>Status: {health.status}</li>
            <li>Version: {health.version}</li>
            <li>Environment: {health.environment}</li>
          </ul>
        )}
        {error && <p className="status-error">{error}</p>}
        {!health && !error && <p>Checking backend health...</p>}
      </section>
    </main>
  );
}
