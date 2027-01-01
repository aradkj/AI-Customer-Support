import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import type {
  DocumentItem,
  DocumentVersionItem,
  KnowledgeCollection,
  ProcessingJobItem,
} from "../types/api";

export function KnowledgeBasePage({ orgId }: { orgId: string }) {
  const [collections, setCollections] = useState<KnowledgeCollection[]>([]);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [selectedColId, setSelectedColId] = useState<string | null>(null);
  const [selectedDoc, setSelectedDoc] = useState<DocumentItem | null>(null);
  const [versions, setVersions] = useState<DocumentVersionItem[]>([]);
  const [jobs, setJobs] = useState<ProcessingJobItem[]>([]);
  const [colName, setColName] = useState("");
  const [colDesc, setColDesc] = useState("");
  const [attachColId, setAttachColId] = useState("");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [c, d] = await Promise.all([
        api.listCollections(orgId),
        selectedColId
          ? api.listCollectionDocuments(orgId, selectedColId).then((items) => ({ items }))
          : api.listDocuments(orgId),
      ]);
      setCollections(c.items);
      setDocs(d.items);
      if (selectedDoc) {
        const refreshed = d.items.find((item) => item.id === selectedDoc.id) ?? null;
        setSelectedDoc(refreshed);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load knowledge base.");
    }
  }, [orgId, selectedColId, selectedDoc]);

  const loadDocDetails = useCallback(
    async (docId: string) => {
      try {
        const [v, j] = await Promise.all([
          api.listDocumentVersions(orgId, docId),
          api.listDocumentJobs(orgId, docId),
        ]);
        setVersions(v);
        setJobs(j);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load document details.");
      }
    },
    [orgId],
  );

  useEffect(() => {
    void load();
  }, [orgId, selectedColId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (selectedDoc) {
      void loadDocDetails(selectedDoc.id);
    } else {
      setVersions([]);
      setJobs([]);
    }
  }, [selectedDoc, loadDocDetails]);

  async function handleCreateCol(e: React.FormEvent) {
    e.preventDefault();
    if (!colName.trim()) return;
    setError(null);
    try {
      await api.createCollection(orgId, colName.trim(), colDesc.trim());
      setColName("");
      setColDesc("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create collection.");
    }
  }

  async function handleArchiveCol(colId: string) {
    setError(null);
    try {
      await api.archiveCollection(orgId, colId);
      if (selectedColId === colId) setSelectedColId(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to archive collection.");
    }
  }

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const res = await api.uploadDocument(orgId, file);
      if (selectedColId) {
        await api.addDocumentToCollection(orgId, selectedColId, res.document.id);
      }
      setSelectedDoc(res.document);
      await load();
      await loadDocDetails(res.document.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleUploadNewVersion(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || !selectedDoc) return;
    setUploading(true);
    setError(null);
    try {
      const res = await api.uploadDocumentVersion(orgId, selectedDoc.id, file);
      setSelectedDoc(res.document);
      await load();
      await loadDocDetails(res.document.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Version upload failed.");
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleRetryJob(docId: string, jobId: string) {
    setError(null);
    try {
      await api.retryDocumentJob(orgId, docId, jobId);
      await load();
      await loadDocDetails(docId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to retry processing job.");
    }
  }

  async function handleArchiveDoc(docId: string) {
    setError(null);
    try {
      const updated = await api.archiveDocument(orgId, docId);
      setSelectedDoc(updated);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to archive document.");
    }
  }

  async function handleDeleteDoc(docId: string) {
    setError(null);
    try {
      await api.deleteDocument(orgId, docId);
      setSelectedDoc(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete document.");
    }
  }

  async function handleAttachToCol() {
    if (!selectedDoc || !attachColId) return;
    setError(null);
    try {
      await api.addDocumentToCollection(orgId, attachColId, selectedDoc.id);
      setAttachColId("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to attach document to collection.");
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
          <div className="row" style={{ marginBottom: "0.5rem" }}>
            <button
              type="button"
              className={`btn btn-sm ${selectedColId === null ? "btn-primary" : ""}`}
              onClick={() => setSelectedColId(null)}
            >
              All Documents
            </button>
          </div>
          {collections.length === 0 ? (
            <EmptyState message="No collections yet." />
          ) : (
            collections.map((c) => (
              <div
                key={c.id}
                className="row"
                style={{ justifyContent: "space-between", padding: "0.4rem 0" }}
              >
                <button
                  type="button"
                  className={`btn btn-sm ${selectedColId === c.id ? "btn-primary" : ""}`}
                  onClick={() => setSelectedColId(c.id)}
                >
                  {c.name}
                </button>
                <div className="row">
                  <StatusBadge value={c.status} />
                  {c.status === "active" && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void handleArchiveCol(c.id)}
                    >
                      Archive
                    </button>
                  )}
                </div>
              </div>
            ))
          )}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Upload Document</h3>
          <p className="muted">Supported: PDF, DOCX, HTML, Markdown, TXT</p>
          <input
            type="file"
            aria-label="Upload document file"
            accept=".pdf,.docx,.html,.htm,.md,.txt"
            onChange={handleUpload}
            disabled={uploading}
          />
          {uploading && <p className="muted">Uploading &amp; indexing...</p>}
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>
            Documents {selectedColId ? "(Filtered by Collection)" : ""}
          </h3>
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
                </tr>
              </thead>
              <tbody>
                {docs.map((d) => (
                  <tr
                    key={d.id}
                    onClick={() => setSelectedDoc(d)}
                    style={{
                      cursor: "pointer",
                      background: selectedDoc?.id === d.id ? "#eff6ff" : undefined,
                    }}
                  >
                    <td>{d.display_name}</td>
                    <td>{d.file_extension}</td>
                    <td>v{d.current_version_number}</td>
                    <td>
                      <StatusBadge value={d.status} />
                      {d.error_message && (
                        <div className="muted" style={{ color: "#b91c1c" }}>
                          {d.error_message}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Document Lifecycle</h3>
          {!selectedDoc ? (
            <EmptyState message="Select a document to inspect versions, jobs, and actions." />
          ) : (
            <>
              <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
                <div>
                  <strong>{selectedDoc.display_name}</strong>
                  <div className="muted" style={{ fontSize: "0.8rem" }}>
                    v{selectedDoc.current_version_number} · {selectedDoc.file_size_bytes} bytes
                  </div>
                </div>
                <StatusBadge value={selectedDoc.status} />
              </div>

              <div className="row" style={{ marginBottom: "0.75rem", flexWrap: "wrap" }}>
                <label className="btn btn-sm" style={{ cursor: "pointer" }}>
                  Upload New Version
                  <input
                    type="file"
                    accept=".pdf,.docx,.html,.htm,.md,.txt"
                    style={{ display: "none" }}
                    onChange={handleUploadNewVersion}
                    disabled={uploading}
                  />
                </label>
                {selectedDoc.status !== "archived" && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => void handleArchiveDoc(selectedDoc.id)}
                  >
                    Archive
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-sm"
                  style={{ color: "#b91c1c" }}
                  onClick={() => void handleDeleteDoc(selectedDoc.id)}
                >
                  Delete
                </button>
              </div>

              {collections.length > 0 && (
                <div className="row" style={{ marginBottom: "0.75rem" }}>
                  <select
                    className="select"
                    aria-label="Attach to collection"
                    style={{ flex: 1 }}
                    value={attachColId}
                    onChange={(e) => setAttachColId(e.target.value)}
                  >
                    <option value="">Select collection...</option>
                    {collections
                      .filter((c) => c.status === "active")
                      .map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}
                        </option>
                      ))}
                  </select>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={!attachColId}
                    onClick={() => void handleAttachToCol()}
                  >
                    Attach
                  </button>
                </div>
              )}

              <h4 style={{ margin: "0.75rem 0 0.35rem" }}>Versions</h4>
              {versions.length === 0 ? (
                <p className="muted">No versions found.</p>
              ) : (
                <table className="table">
                  <thead>
                    <tr>
                      <th>Version</th>
                      <th>Parsing</th>
                      <th>Indexing</th>
                    </tr>
                  </thead>
                  <tbody>
                    {versions.map((v) => (
                      <tr key={v.id}>
                        <td>v{v.version_number}</td>
                        <td>
                          <StatusBadge value={v.parsing_status} />
                        </td>
                        <td>
                          <StatusBadge value={v.indexing_status} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}

              <h4 style={{ margin: "0.75rem 0 0.35rem" }}>Processing Jobs</h4>
              {jobs.length === 0 ? (
                <p className="muted">No processing jobs recorded.</p>
              ) : (
                <table className="table">
                  <thead>
                    <tr>
                      <th>Status</th>
                      <th>Attempts</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {jobs.map((j) => (
                      <tr key={j.id}>
                        <td>
                          <StatusBadge value={j.status} />
                          {j.error_message && (
                            <div className="muted" style={{ color: "#b91c1c" }}>
                              {j.error_message}
                            </div>
                          )}
                        </td>
                        <td>
                          {j.attempts}/{j.max_attempts}
                        </td>
                        <td>
                          {j.status === "failed" && j.attempts < j.max_attempts ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => void handleRetryJob(selectedDoc.id, j.id)}
                            >
                              Retry
                            </button>
                          ) : (
                            "—"
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
