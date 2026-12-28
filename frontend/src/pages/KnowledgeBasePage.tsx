import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import type { DocumentItem, KnowledgeCollection } from "../types/api";

export function KnowledgeBasePage({ orgId }: { orgId: string }) {
  const [collections, setCollections] = useState<KnowledgeCollection[]>([]);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [colName, setColName] = useState("");
  const [colDesc, setColDesc] = useState("");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [c, d] = await Promise.all([api.listCollections(orgId), api.listDocuments(orgId)]);
      setCollections(c.items);
      setDocs(d.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load knowledge base.");
    }
  }, [orgId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleCreateCol(e: React.FormEvent) {
    e.preventDefault();
    if (!colName.trim()) return;
    setError(null);
    try {
      await api.createCollection(orgId, colName.trim(), colDesc.trim());
      setColName("");
      setColDesc("");
      void load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create collection.");
    }
  }

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      await api.uploadDocument(orgId, file);
      void load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  return (
    <div>
      {error && <ErrorBanner message={error} onRetry={load} />}
      <div className="grid-2" style={{ marginBottom: "1rem" }}>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Knowledge Collections</h3>
          <form onSubmit={handleCreateCol} className="row" style={{ marginBottom: "0.75rem" }}>
            <input
              className="input"
              style={{ flex: 1 }}
              placeholder="Collection name"
              value={colName}
              onChange={(e) => setColName(e.target.value)}
            />
            <button type="submit" className="btn btn-primary btn-sm">
              + Add
            </button>
          </form>
          {collections.length === 0 ? (
            <EmptyState message="No collections yet." />
          ) : (
            collections.map((c) => (
              <div key={c.id} className="row" style={{ justifyContent: "space-between", padding: "0.4rem 0" }}>
                <strong>{c.name}</strong>
                <StatusBadge value={c.status} />
              </div>
            ))
          )}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Upload Document</h3>
          <p className="muted">Supported: PDF, DOCX, HTML, Markdown, TXT</p>
          <input
            type="file"
            accept=".pdf,.docx,.html,.htm,.md,.txt"
            onChange={handleUpload}
            disabled={uploading}
          />
          {uploading && <p className="muted">Uploading & indexing...</p>}
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Documents</h3>
        {docs.length === 0 ? (
          <EmptyState message="No documents uploaded yet." />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Version</th>
                <th>Status</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.id}>
                  <td>{d.display_name}</td>
                  <td>{d.file_extension}</td>
                  <td>v{d.current_version}</td>
                  <td>
                    <StatusBadge value={d.status} />
                    {d.processing_error && (
                      <div className="muted" style={{ color: "#b91c1c" }}>
                        {d.processing_error}
                      </div>
                    )}
                  </td>
                  <td>{new Date(d.updated_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
