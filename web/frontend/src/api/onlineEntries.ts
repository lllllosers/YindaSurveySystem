import { api } from "./http";
import type { EngineeringAsset } from "./surveyTasks";

export type ReviewStage = "office" | "department" | "team";
export const reviewStageLabels: Record<string, string> = { office: "所级审核", department: "处级审核", team: "专班审核", legacy: "在线审核" };

export interface ReviewCycle {
  revision_no: number;
  submitted_at: string;
  submitted_by_username: string;
  decisions: Array<{ stage: string; decision: "accept" | "reject"; actor_username: string; notes: string | null; at: string }>;
}

export type OnlineEntryStatus = "draft" | "submitted" | "accepted" | "rejected" | "imported";

export interface FormField {
  key: string;
  label: string;
  display_label: string;
  input_type: string;
  required: boolean;
  unit: string | null;
  placeholder: string | null;
  maximum: number | null;
  choices: string[];
}

export interface FormSection {
  title: string;
  rows: Array<{ field_keys: string[]; label: string | null; separator: string | null }>;
}

export interface OnlineFormDefinition {
  form_code: string;
  form_number: string;
  form_name: string;
  asset_type: string;
  asset_name_field: string;
  fields: FormField[];
  sections: FormSection[];
  evaluation_items: Array<{
    item_code: string;
    category: string;
    item_name: string;
    standards: Record<string, string>;
  }>;
  grade_options: string[];
  evaluation_title: string;
  evaluation_note: string | null;
  conclusion_title: string;
}

export interface OnlineEntry {
  entry_uid: string;
  task_uid: string;
  task_name: string;
  project_uid: string;
  project_name: string;
  survey_batch_uid: string;
  batch_name: string;
  management_scope_uid: string;
  organization_unit_uid: string;
  organization_name: string;
  canal_unit_uid: string;
  canal_name: string;
  form_code: string;
  form_name: string;
  asset_name: string | null;
  engineering_asset_uid: string | null;
  duplicate_candidates: EngineeringAsset[];
  form_data: Record<string, unknown>;
  evaluations: Array<Record<string, unknown>>;
  conclusion: Record<string, unknown>;
  media: OnlineMedia[];
  status: OnlineEntryStatus;
  revision_no: number;
  review_stage: ReviewStage | null;
  can_review: boolean;
  review_history: ReviewCycle[];
  review_notes: string | null;
  created_by_username: string;
  modified_by_username: string | null;
  submitted_by_username: string | null;
  submitted_at: string | null;
  reviewed_by_username: string | null;
  reviewed_at: string | null;
  imported_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface OnlineMedia {
  media_uid: string;
  original_filename: string;
  media_kind: "photo" | "video";
  media_role: string;
  part_name: string | null;
  notes: string | null;
  file_size: number;
  file_sha256: string;
  uploaded_at: string;
  entry_revision: number;
}

export interface OnlineEntryPage {
  items: OnlineEntry[];
  total: number;
  limit: number;
  offset: number;
  summary: Record<OnlineEntryStatus, number>;
}

export interface EntryContent {
  form_data: Record<string, unknown>;
  evaluations: Array<Record<string, unknown>>;
  conclusion: Record<string, unknown>;
}

export async function getOnlineFormDefinitions(): Promise<OnlineFormDefinition[]> {
  return (await api.get<OnlineFormDefinition[]>("/online-entries/form-definitions")).data;
}

export async function listOnlineEntries(params?: { status?: string; task_uid?: string; mine?: boolean; limit?: number; offset?: number }): Promise<OnlineEntryPage> {
  return (await api.get<OnlineEntryPage>("/online-entries", { params })).data;
}

export async function getOnlineEntry(entryUid: string): Promise<OnlineEntry> {
  return (await api.get<OnlineEntry>(`/online-entries/${entryUid}`)).data;
}

export async function deleteOnlineEntry(entry: OnlineEntry): Promise<void> {
  await api.delete(`/online-entries/${entry.entry_uid}`, { params: { revision_no: entry.revision_no } });
}

export async function createOnlineEntry(
  payload: EntryContent & { task_uid: string; management_scope_uid: string; form_code: string; engineering_asset_uid?: string | null },
): Promise<OnlineEntry> {
  return (await api.post<OnlineEntry>("/online-entries", payload)).data;
}

export async function updateOnlineEntry(entryUid: string, payload: EntryContent & { revision_no: number; engineering_asset_uid?: string | null }): Promise<OnlineEntry> {
  return (await api.put<OnlineEntry>(`/online-entries/${entryUid}`, payload)).data;
}

export async function submitOnlineEntry(entry: OnlineEntry): Promise<OnlineEntry> {
  return (await api.post<OnlineEntry>(`/online-entries/${entry.entry_uid}/submit`, undefined,
    { params: { revision_no: entry.revision_no } })).data;
}

export async function reviewOnlineEntry(
  entry: OnlineEntry,
  decision: "accept" | "reject",
  notes: string | null,
): Promise<OnlineEntry> {
  const { entry_uid, revision_no, review_stage } = entry;
  return (await api.post<OnlineEntry>(`/online-entries/${entry_uid}/review`, { decision, notes, revision_no, review_stage })).data;
}

type BatchOutcome = { entry_uid: string; ok: boolean; error?: string };

export async function submitOnlineBatch(rows: OnlineEntry[]): Promise<BatchOutcome[]> {
  const entries = rows.map(({ entry_uid, revision_no }) => ({ entry_uid, revision_no }));
  return (await api.post<BatchOutcome[]>("/online-entries/batch-submit", { entries })).data;
}

export async function reviewOnlineBatch(rows: OnlineEntry[], decision: "accept" | "reject", notes: string | null): Promise<BatchOutcome[]> {
  const entries = rows.map(({ entry_uid, revision_no, review_stage }) => ({ entry_uid, revision_no, review_stage }));
  return (await api.post<BatchOutcome[]>("/online-entries/batch-review", { entries, decision, notes, }, { timeout: 0 })).data;
}

export async function uploadOnlineMedia(entry: OnlineEntry, file: File, uploadUid: string, onProgress: (loaded: number) => void): Promise<OnlineMedia> {
  return (await api.put<OnlineMedia>(`/online-entries/${entry.entry_uid}/media`, file, {
    params: { filename: file.name, upload_uid: uploadUid, revision_no: entry.revision_no },
    headers: { "Content-Type": "application/octet-stream" },
    onUploadProgress: ({ loaded }) => onProgress(loaded),
    timeout: 0,
  })).data;
}

export async function deleteOnlineMedia(entry: OnlineEntry, mediaUid: string): Promise<void> {
  await api.delete(`/online-entries/${entry.entry_uid}/media/${mediaUid}`, { params: { revision_no: entry.revision_no } });
}

export function onlineMediaUrl(entryUid: string, mediaUid: string, download = false): string {
  return `/api/v1/online-entries/${entryUid}/media/${mediaUid}${download ? "?download=true" : ""}`;
}
