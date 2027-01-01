export type OrgRole = "owner" | "org_admin" | "supervisor" | "support_agent" | "viewer";

export interface HealthResponse {
  status: string;
  version: string;
  environment: string;
}

export interface ReadinessResponse {
  status: string;
  version: string;
  dependencies: Record<string, { status: string; detail: string }>;
}

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  is_platform_admin: boolean;
  status: string;
}

export interface AuthTokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  user: UserProfile;
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  status: string;
  data_transfer_policy: "local_only" | "cloud_allowed" | "hybrid_with_data_restrictions";
}

export interface Membership {
  id: string;
  organization_id: string;
  user_id: string;
  role: OrgRole;
  status: string;
  user_email?: string;
}

export interface InvitationCreated {
  invitation: {
    id: string;
    email: string;
    role: OrgRole;
    status: string;
  };
  invitation_token: string;
  email_sent: boolean;
  delivery_note: string;
}

export interface CitationRef {
  citation_id: string;
  document_id?: string;
  version_id?: string;
  version_number?: number;
  chunk_id?: string;
  display_name?: string;
  page_number?: number | null;
  heading_path?: string[];
}

export interface Conversation {
  id: string;
  organization_id: string;
  owner_user_id: string | null;
  collection_id: string | null;
  subject: string;
  language: string;
  status: "open" | "handoff_requested" | "closed";
  handoff_recommended: boolean;
  handoff_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationMessage {
  id: string;
  conversation_id: string;
  role: string;
  content: string;
  is_internal: boolean;
  language: string | null;
  citations_json: CitationRef[];
  created_at: string;
}

export interface AgentExecution {
  id: string;
  outcome: string;
  language: string;
  intent: string;
  risk_decision: string;
  evidence_outcome: string;
  prompt_injection_detected: boolean;
  handoff_recommended: boolean;
  handoff_reason: string | null;
  abstention_reason: string | null;
  citations_json: CitationRef[];
  total_latency_ms: number;
  created_at: string;
}

export interface SendMessageResponse {
  customer_message: ConversationMessage;
  assistant_message: ConversationMessage;
  execution: AgentExecution;
  handoff_ticket_id: string | null;
  handoff_ticket_number: string | null;
  handoff_ticket_created: boolean;
  ticket_creation_status: string | null;
}

export interface Ticket {
  id: string;
  organization_id: string;
  ticket_number: string;
  customer_user_id: string | null;
  conversation_id: string | null;
  subject: string;
  description: string;
  status: string;
  priority: string;
  category: string;
  source: string;
  handoff_reason: string | null;
  handoff_summary: string | null;
  evidence_refs_json: CitationRef[];
  assigned_to_user_id: string | null;
  version: number;
  reopen_count: number;
  created_at: string;
  updated_at: string;
}

export interface TicketListResponse {
  items: Ticket[];
  total: number;
  limit: number;
  offset: number;
}

export interface TicketMessage {
  id: string;
  ticket_id: string;
  author_user_id: string | null;
  message_type: "customer_reply" | "operator_reply" | "internal_note" | "system_event";
  content: string;
  is_internal: boolean;
  created_at: string;
}

export interface TicketHistory {
  ticket: Ticket;
  messages: TicketMessage[];
  assignments: Array<{
    id: string;
    previous_assignee_id: string | null;
    new_assignee_id: string | null;
    reason: string;
    created_at: string;
  }>;
  escalations: Array<{
    id: string;
    previous_priority: string;
    new_priority: string;
    reason: string;
    created_at: string;
  }>;
}

export interface KnowledgeCollection {
  id: string;
  organization_id?: string;
  name: string;
  description: string;
  status: string;
  archived_at?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface DocumentItem {
  id: string;
  organization_id?: string;
  display_name: string;
  original_filename: string;
  file_extension: string;
  file_size_bytes: number;
  status: string;
  current_version_id?: string | null;
  current_version_number: number;
  error_message: string | null;
  archived_at?: string | null;
  created_at?: string;
  updated_at: string;
}

export interface DocumentVersionItem {
  id: string;
  document_id: string;
  version_number: number;
  content_checksum: string;
  file_size_bytes: number;
  parsing_status: string;
  indexing_status: string;
  error_message: string | null;
  created_at: string;
}

export interface ProcessingJobItem {
  id: string;
  document_id: string;
  version_id: string;
  status: string;
  attempts: number;
  max_attempts: number;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface DocumentUploadResponse {
  document: DocumentItem;
  version: DocumentVersionItem;
  job: ProcessingJobItem;
}

export interface OrgAIConfig {
  organization_id: string;
  preferred_chat_provider: string | null;
  preferred_chat_model: string | null;
  preferred_embedding_provider: string | null;
  preferred_embedding_model: string | null;
  allowed_providers_json: string[];
  allow_cloud_fallback: boolean;
}

export interface RecentActivityItem {
  id: string;
  action: string;
  target_type: string;
  target_id: string | null;
  outcome: string;
  created_at: string;
}

export interface AnalyticsOverview {
  organization_id: string;
  total_tickets: number;
  open_unresolved_tickets: number;
  unassigned_tickets: number;
  total_escalations: number;
  active_conversations: number;
  handoff_conversations: number;
  tickets_by_status: Record<string, number>;
  tickets_by_priority: Record<string, number>;
  tickets_by_category: Record<string, number>;
  operator_workload: Array<{ assignee_user_id: string | null; ticket_count: number }>;
  total_collections: number;
  documents_by_status: Record<string, number>;
  failed_documents: number;
  ai_total_requests: number;
  ai_failed_requests: number;
  ai_total_tokens: number;
  ai_avg_latency_ms: number | null;
  recent_activity: RecentActivityItem[];
}

export interface IntegrationInstance {
  id: string;
  organization_id: string;
  provider_type: "webhook" | "reference_echo";
  name: string;
  status: "active" | "disabled" | "error";
  endpoint_url: string | null;
  secret_hint: string | null;
  subscribed_events_json: string[];
  last_health_state: string;
  last_error: string | null;
  last_checked_at: string | null;
}

export interface WebhookDelivery {
  id: string;
  integration_id: string;
  event_type: string;
  idempotency_key: string;
  payload_version: string;
  status: string;
  attempts: number;
  max_attempts: number;
  terminal_failure: boolean;
  http_status: number | null;
  last_error: string | null;
  lease_owner: string | null;
  lease_expires_at: string | null;
  last_attempt_at: string | null;
  next_retry_at: string | null;
  delivered_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DeliveryMetrics {
  pending: number;
  processing: number;
  delivered: number;
  failed: number;
  skipped: number;
  due_retries: number;
  terminal_failures: number;
  expired_leases: number;
}
