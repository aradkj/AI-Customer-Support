import type {
  AnalyticsOverview,
  AuthTokenResponse,
  Conversation,
  ConversationMessage,
  DocumentItem,
  DocumentUploadResponse,
  DocumentVersionItem,
  HealthResponse,
  IntegrationInstance,
  InvitationCreated,
  KnowledgeCollection,
  Membership,
  OrgAIConfig,
  Organization,
  ProcessingJobItem,
  ReadinessResponse,
  SendMessageResponse,
  Ticket,
  TicketHistory,
  TicketListResponse,
  TicketMessage,
  UserProfile,
  WebhookDelivery,
} from "../types/api";

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

export class AppApiError extends Error {
  status: number;
  code: string;
  requestId?: string;

  constructor(message: string, status: number, code = "api_error", requestId?: string) {
    super(message);
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

// Access token kept strictly in memory (never stored in localStorage/sessionStorage).
let memoryAccessToken: string | null = null;
let onUnauthorized: (() => void) | null = null;

export function setAccessToken(token: string | null): void {
  memoryAccessToken = token;
}

export function getAccessToken(): string | null {
  return memoryAccessToken;
}

export function getApiBaseUrl(): string {
  return API_BASE;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorized = handler;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!(init?.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (memoryAccessToken) {
    headers.set("Authorization", `Bearer ${memoryAccessToken}`);
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  });

  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    let code = "api_error";
    let requestId: string | undefined;
    try {
      const payload = (await response.json()) as {
        error?: { message?: string; code?: string; request_id?: string };
      };
      if (payload?.error) {
        message = payload.error.message ?? message;
        code = payload.error.code ?? code;
        requestId = payload.error.request_id;
      }
    } catch {
      // keep HTTP status text
    }
    if (response.status === 401 && onUnauthorized) {
      onUnauthorized();
    }
    throw new AppApiError(message, response.status, code, requestId);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export const api = {
  // Health
  health: () => requestJson<HealthResponse>("/api/v1/health"),
  readiness: () => requestJson<ReadinessResponse>("/api/v1/ready"),

  // Auth & Profile
  login: (email: string, password: string) =>
    requestJson<AuthTokenResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  register: (email: string, password: string, fullName: string) =>
    requestJson<UserProfile>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password, full_name: fullName }),
    }),
  logout: () => requestJson<void>("/api/v1/auth/logout", { method: "POST" }),
  me: () => requestJson<UserProfile>("/api/v1/users/me"),

  // Organizations, Members & Invitations
  listOrgs: () =>
    requestJson<{ items: Organization[]; total: number }>("/api/v1/organizations"),
  createOrg: (name: string, slug: string) =>
    requestJson<Organization>("/api/v1/organizations", {
      method: "POST",
      body: JSON.stringify({ name, slug }),
    }),
  listMembers: (orgId: string) =>
    requestJson<{ items: Membership[] }>(`/api/v1/organizations/${orgId}/members`),
  inviteMember: (orgId: string, email: string, role: string) =>
    requestJson<InvitationCreated>(`/api/v1/organizations/${orgId}/invitations`, {
      method: "POST",
      body: JSON.stringify({ email, role }),
    }),
  acceptInvitation: (token: string) =>
    requestJson<{ id: string }>("/api/v1/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),

  // Customer Support Chat (Phase 4)
  listConversations: (orgId: string) =>
    requestJson<Conversation[]>(`/api/v1/organizations/${orgId}/conversations`),
  createConversation: (orgId: string, subject: string, language: string) =>
    requestJson<Conversation>(`/api/v1/organizations/${orgId}/conversations`, {
      method: "POST",
      body: JSON.stringify({ subject, language }),
    }),
  listConversationMessages: (orgId: string, convId: string) =>
    requestJson<ConversationMessage[]>(
      `/api/v1/organizations/${orgId}/conversations/${convId}/messages`,
    ),
  sendChatMessage: (orgId: string, convId: string, message: string) =>
    requestJson<SendMessageResponse>(
      `/api/v1/organizations/${orgId}/conversations/${convId}/messages`,
      { method: "POST", body: JSON.stringify({ message }) },
    ),
  closeConversation: (orgId: string, convId: string) =>
    requestJson<Conversation>(`/api/v1/organizations/${orgId}/conversations/${convId}/close`, {
      method: "POST",
    }),
  reopenConversation: (orgId: string, convId: string) =>
    requestJson<Conversation>(`/api/v1/organizations/${orgId}/conversations/${convId}/reopen`, {
      method: "POST",
    }),

  // Customer & Operator Tickets (Phase 5 / 5.1)
  listMyTickets: (orgId: string) =>
    requestJson<TicketListResponse>(`/api/v1/organizations/${orgId}/tickets/my`),
  listTickets: (orgId: string, params: URLSearchParams) =>
    requestJson<TicketListResponse>(
      `/api/v1/organizations/${orgId}/tickets?${params.toString()}`,
    ),
  getTicket: (orgId: string, ticketId: string) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}`),
  listTicketMessages: (orgId: string, ticketId: string) =>
    requestJson<TicketMessage[]>(
      `/api/v1/organizations/${orgId}/tickets/${ticketId}/messages`,
    ),
  getTicketHistory: (orgId: string, ticketId: string) =>
    requestJson<TicketHistory>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/history`),
  createTicket: (orgId: string, payload: { subject: string; description: string }) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  addCustomerReply: (orgId: string, ticketId: string, content: string) =>
    requestJson<TicketMessage>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  addOperatorReply: (orgId: string, ticketId: string, content: string) =>
    requestJson<TicketMessage>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/reply`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  addInternalNote: (orgId: string, ticketId: string, content: string) =>
    requestJson<TicketMessage>(
      `/api/v1/organizations/${orgId}/tickets/${ticketId}/internal-notes`,
      { method: "POST", body: JSON.stringify({ content }) },
    ),
  assignTicket: (orgId: string, ticketId: string, assigneeUserId: string, version: number) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/assign`, {
      method: "POST",
      body: JSON.stringify({ assignee_user_id: assigneeUserId, expected_version: version }),
    }),
  unassignTicket: (orgId: string, ticketId: string, version: number) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/unassign`, {
      method: "POST",
      body: JSON.stringify({ expected_version: version }),
    }),
  escalateTicket: (
    orgId: string,
    ticketId: string,
    reason: string,
    priority: string,
    version: number,
  ) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/escalate`, {
      method: "POST",
      body: JSON.stringify({ reason, new_priority: priority, expected_version: version }),
    }),
  resolveTicket: (orgId: string, ticketId: string, version: number) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ expected_version: version }),
    }),
  closeTicket: (orgId: string, ticketId: string, version: number) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/close`, {
      method: "POST",
      body: JSON.stringify({ expected_version: version }),
    }),
  reopenTicket: (orgId: string, ticketId: string, reason: string, version?: number) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/reopen`, {
      method: "POST",
      body: JSON.stringify({ reason, expected_version: version }),
    }),
  transitionTicketStatus: (
    orgId: string,
    ticketId: string,
    status: string,
    reason: string,
    version: number,
  ) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/status`, {
      method: "POST",
      body: JSON.stringify({ status, reason, expected_version: version }),
    }),
  updateTicketPriority: (
    orgId: string,
    ticketId: string,
    priority: string,
    reason: string,
    version: number,
  ) =>
    requestJson<Ticket>(`/api/v1/organizations/${orgId}/tickets/${ticketId}/priority`, {
      method: "PATCH",
      body: JSON.stringify({ priority, reason, expected_version: version }),
    }),

  // Analytics (Phase 6)
  analyticsOverview: (orgId: string) =>
    requestJson<AnalyticsOverview>(`/api/v1/organizations/${orgId}/analytics/overview`),

  // Knowledge Base & Documents (Phase 2 / 8)
  listCollections: (orgId: string) =>
    requestJson<{ items: KnowledgeCollection[] }>(`/api/v1/organizations/${orgId}/collections`),
  createCollection: (orgId: string, name: string, description: string) =>
    requestJson<KnowledgeCollection>(`/api/v1/organizations/${orgId}/collections`, {
      method: "POST",
      body: JSON.stringify({ name, description }),
    }),
  archiveCollection: (orgId: string, collectionId: string) =>
    requestJson<KnowledgeCollection>(
      `/api/v1/organizations/${orgId}/collections/${collectionId}/archive`,
      { method: "POST" },
    ),
  listCollectionDocuments: (orgId: string, collectionId: string) =>
    requestJson<DocumentItem[]>(
      `/api/v1/organizations/${orgId}/collections/${collectionId}/documents`,
    ),
  addDocumentToCollection: (orgId: string, collectionId: string, documentId: string) =>
    requestJson<{ collection_id: string; document_id: string }>(
      `/api/v1/organizations/${orgId}/collections/${collectionId}/documents`,
      { method: "POST", body: JSON.stringify({ document_id: documentId }) },
    ),
  removeDocumentFromCollection: (orgId: string, collectionId: string, documentId: string) =>
    requestJson<void>(
      `/api/v1/organizations/${orgId}/collections/${collectionId}/documents/${documentId}`,
      { method: "DELETE" },
    ),
  listDocuments: (orgId: string) =>
    requestJson<{ items: DocumentItem[] }>(`/api/v1/organizations/${orgId}/documents`),
  uploadDocument: (orgId: string, file: File, displayName?: string) => {
    const form = new FormData();
    form.append("file", file);
    const qs = displayName ? `?display_name=${encodeURIComponent(displayName)}` : "";
    return requestJson<DocumentUploadResponse>(
      `/api/v1/organizations/${orgId}/documents${qs}`,
      {
        method: "POST",
        body: form,
      },
    );
  },
  uploadDocumentVersion: (orgId: string, documentId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return requestJson<DocumentUploadResponse>(
      `/api/v1/organizations/${orgId}/documents/${documentId}/versions`,
      { method: "POST", body: form },
    );
  },
  listDocumentVersions: (orgId: string, documentId: string) =>
    requestJson<DocumentVersionItem[]>(
      `/api/v1/organizations/${orgId}/documents/${documentId}/versions`,
    ),
  listDocumentJobs: (orgId: string, documentId: string) =>
    requestJson<ProcessingJobItem[]>(
      `/api/v1/organizations/${orgId}/documents/${documentId}/jobs`,
    ),
  retryDocumentJob: (orgId: string, documentId: string, jobId: string) =>
    requestJson<ProcessingJobItem>(
      `/api/v1/organizations/${orgId}/documents/${documentId}/jobs/${jobId}/retry`,
      { method: "POST" },
    ),
  archiveDocument: (orgId: string, documentId: string) =>
    requestJson<DocumentItem>(`/api/v1/organizations/${orgId}/documents/${documentId}/archive`, {
      method: "POST",
    }),
  deleteDocument: (orgId: string, documentId: string) =>
    requestJson<void>(`/api/v1/organizations/${orgId}/documents/${documentId}`, {
      method: "DELETE",
    }),

  // AI Configuration (Phase 3)
  getAIConfig: (orgId: string) =>
    requestJson<OrgAIConfig>(`/api/v1/organizations/${orgId}/ai/config`),
  updateAIConfig: (orgId: string, payload: Partial<OrgAIConfig>) =>
    requestJson<OrgAIConfig>(`/api/v1/organizations/${orgId}/ai/config`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  // Integrations (Phase 6)
  listIntegrations: (orgId: string) =>
    requestJson<IntegrationInstance[]>(`/api/v1/organizations/${orgId}/integrations`),
  createIntegration: (
    orgId: string,
    payload: {
      provider_type: "webhook" | "reference_echo";
      name: string;
      endpoint_url?: string;
      signing_secret?: string;
    },
  ) =>
    requestJson<IntegrationInstance>(`/api/v1/organizations/${orgId}/integrations`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateIntegration: (
    orgId: string,
    integrationId: string,
    payload: { name?: string; status?: "active" | "disabled"; endpoint_url?: string },
  ) =>
    requestJson<IntegrationInstance>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}`,
      { method: "PATCH", body: JSON.stringify(payload) },
    ),
  rotateIntegrationSecret: (orgId: string, integrationId: string) =>
    requestJson<{ integration: IntegrationInstance; signing_secret: string }>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}/rotate-secret`,
      { method: "POST", body: JSON.stringify({}) },
    ),
  triggerTestEvent: (orgId: string, integrationId: string, eventType = "integration.test") =>
    requestJson<WebhookDelivery>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}/test-event`,
      { method: "POST", body: JSON.stringify({ event_type: eventType }) },
    ),
  retryDelivery: (orgId: string, integrationId: string, deliveryId: string) =>
    requestJson<WebhookDelivery>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}/deliveries/${deliveryId}/retry`,
      { method: "POST" },
    ),
  forceRetryDelivery: (orgId: string, integrationId: string, deliveryId: string) =>
    requestJson<WebhookDelivery>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}/deliveries/${deliveryId}/force-retry`,
      { method: "POST" },
    ),
  getDeliveryMetrics: (orgId: string) =>
    requestJson<import("../types/api").DeliveryMetrics>(
      `/api/v1/organizations/${orgId}/integrations/deliveries/metrics`,
    ),
  deleteIntegration: (orgId: string, integrationId: string) =>
    requestJson<void>(`/api/v1/organizations/${orgId}/integrations/${integrationId}`, {
      method: "DELETE",
    }),
  checkIntegrationHealth: (orgId: string, integrationId: string) =>
    requestJson<IntegrationInstance>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}/health`,
      { method: "POST" },
    ),
  listDeliveries: (orgId: string, integrationId: string) =>
    requestJson<WebhookDelivery[]>(
      `/api/v1/organizations/${orgId}/integrations/${integrationId}/deliveries`,
    ),
};
