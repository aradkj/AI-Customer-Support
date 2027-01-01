import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { ErrorBanner, StatusBadge } from "../components/States";
import { useAuthOrg } from "../context/AuthOrgContext";
import type { Membership } from "../types/api";

export function OrganizationsPage({ orgId }: { orgId: string }) {
  const { refreshOrgs, isAdminPlus } = useAuthOrg();
  const [members, setMembers] = useState<Membership[]>([]);
  const [orgName, setOrgName] = useState("");
  const [orgSlug, setOrgSlug] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState("support_agent");
  const [inviteNote, setInviteNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!orgId) {
      setMembers([]);
      return;
    }
    try {
      const res = await api.listMembers(orgId);
      setMembers(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load members.");
    }
  }, [orgId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleCreateOrg(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api.createOrg(orgName.trim(), orgSlug.trim());
      setOrgName("");
      setOrgSlug("");
      await refreshOrgs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create organization.");
    }
  }

  async function handleInvite(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setInviteNote(null);
    try {
      const res = await api.inviteMember(orgId, inviteEmail.trim(), inviteRole);
      setInviteEmail("");
      setInviteNote(
        `Invitation created (email_sent=${String(res.email_sent)}). One-time token: ${res.invitation_token}`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to invite member.");
    }
  }

  return (
    <div className="grid-2">
      <div className="card">
        <h3 style={{ marginTop: 0 }}>Members</h3>
        {error && <ErrorBanner message={error} onRetry={load} />}
        <table className="table">
          <thead>
            <tr>
              <th>User</th>
              <th>Role</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {members.map((m) => (
              <tr key={m.id}>
                <td>{m.user_email ?? m.user_id}</td>
                <td>{m.role}</td>
                <td>
                  <StatusBadge value={m.status} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Create Organization</h3>
          <form onSubmit={handleCreateOrg}>
            <div className="field">
              <label htmlFor="o-name">Name</label>
              <input
                id="o-name"
                className="input"
                value={orgName}
                onChange={(e) => setOrgName(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="o-slug">Slug</label>
              <input
                id="o-slug"
                className="input"
                value={orgSlug}
                onChange={(e) => setOrgSlug(e.target.value)}
                required
              />
            </div>
            <button type="submit" className="btn btn-primary btn-sm">
              + Create Org
            </button>
          </form>
        </div>

        {orgId && isAdminPlus && (
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Invite Member</h3>
            {inviteNote && <div className="alert alert-info">{inviteNote}</div>}
            <form onSubmit={handleInvite}>
              <div className="field">
                <label htmlFor="inv-email">Email</label>
                <input
                  id="inv-email"
                  type="email"
                  className="input"
                  value={inviteEmail}
                  onChange={(e) => setInviteEmail(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="inv-role">Role</label>
                <select
                  id="inv-role"
                  className="select"
                  value={inviteRole}
                  onChange={(e) => setInviteRole(e.target.value)}
                >
                  <option value="viewer">viewer</option>
                  <option value="support_agent">support_agent</option>
                  <option value="supervisor">supervisor</option>
                  <option value="org_admin">org_admin</option>
                </select>
              </div>
              <button type="submit" className="btn btn-primary btn-sm">
                Send Invitation
              </button>
            </form>
          </div>
        )}
      </div>
    </div>
  );
}
