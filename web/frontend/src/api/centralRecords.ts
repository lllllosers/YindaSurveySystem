import { api } from "./http";
import type { EngineeringAsset } from "./surveyTasks";

export interface CentralRecord {
  survey_record_uid: string;
  engineering_asset_uid: string;
  asset_name: string | null;
  asset_type: string | null;
  business_code: string | null;
  project_uid: string;
  survey_batch_uid: string;
  form_code: string;
  organization_unit_uid: string;
  organization_name: string;
  canal_unit_uid: string;
  canal_name: string;
  source_task_uid: string | null;
  source_management_scope_uid: string | null;
  record_status: string | null;
  revision_no: number;
  current_submission_uid: string;
  imported_at: string;
  updated_at: string;
}

export interface CentralRecordDetail extends CentralRecord {
  record_payload: Record<string, unknown>;
  asset_payload: Record<string, unknown>;
  inspections: Record<string, unknown>[];
  media: Record<string, unknown>[];
}

export interface NamedCount {
  key: string;
  name: string;
  count: number;
}

export interface CentralRecordSummary {
  asset_count: number;
  record_count: number;
  inspection_count: number;
  media_count: number;
  by_form: NamedCount[];
  by_organization: NamedCount[];
  by_canal: NamedCount[];
}

export interface CentralRecordFilters {
  project_uid?: string;
  survey_batch_uid?: string;
  grade?: string;
  search?: string;
  form_code?: string;
  engineering_asset_uid?: string;
  organization_unit_uid?: string;
  canal_unit_uid?: string;
  limit?: number;
  offset?: number;
}

export interface LedgerAsset extends EngineeringAsset {
  project_name: string | null;
  organization_name: string | null;
  canal_name: string | null;
  record_count: number;
}

export async function listEngineeringLedger(params: { search: string; offset: number; limit: number }) {
  return (await api.get<{ items: LedgerAsset[]; total: number }>("/central-records/engineering-assets", { params })).data;
}

export async function listCentralRecords(filters: CentralRecordFilters = {}) {
  const response = await api.get("/central-records", { params: filters });
  return response.data;
}

export async function getCentralRecord(uid: string): Promise<CentralRecordDetail> {
  const response = await api.get<CentralRecordDetail>(`/central-records/${uid}`);
  return response.data;
}

export async function getCentralRecordSummary(): Promise<CentralRecordSummary> {
  const response = await api.get<CentralRecordSummary>("/central-records/summary");
  return response.data;
}

export function centralRecordMediaUrl(recordUid: string, mediaUid: string): string {
  return `/api/v1/central-records/${recordUid}/media/${mediaUid}`;
}

export function centralRecordExportUrl(filters: CentralRecordFilters = {}): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return `/api/v1/central-records/export.csv${query ? `?${query}` : ""}`;
}

export async function downloadCentralOriginalForm(uid: string): Promise<void> {
  const response = await api.get<Blob>(
    `/central-records/${encodeURIComponent(uid)}/original-form.xlsx`,
    { responseType: "blob", timeout: 60000 },
  );
  const disposition = String(response.headers["content-disposition"] || "");
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const filename = encoded ? decodeURIComponent(encoded) : "正式原表.xlsx";
  const url = URL.createObjectURL(response.data);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
