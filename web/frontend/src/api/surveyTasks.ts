import { api } from "./http";


export type TaskTargetType = "department" | "water_office";
export type TaskStatus = "draft" | "issued" | "downloaded" | "in_progress" | "result_received" | "pending_close" | "closed" | "cancelled";
export type TaskAction = "issue" | "start" | "request_close" | "return" | "close" | "cancel";

export interface SurveyTask {
  task_uid: string;
  package_uid: string;
  project_uid: string;
  project_name: string;
  survey_batch_uid: string;
  batch_name: string;
  batch_code: string;
  task_name: string;
  notes: string | null;
  target_unit_type: TaskTargetType;
  department_uid: string;
  department_name: string;
  organization_unit_uid: string;
  organization_name: string;
  parent_task_uid: string | null;
  root_task_uid: string;
  task_depth: number;
  managed: boolean;
  assignee_user_uid: string | null;
  can_split: boolean;
  can_handle: boolean;
  can_reassign: boolean;
  actions: TaskAction[];
  selected_scope_count: number;
  reference_canal_count: number;
  reference_organization_count: number;
  form_count: number;
  file_sha256: string;
  file_size: number;
  status: TaskStatus;
  download_count: number;
  first_downloaded_at: string | null;
  last_downloaded_at: string | null;
  created_by_username: string;
  created_at: string;
  source_channel: "web_center" | "desktop_handover";
  source_filename: string | null;
}

export interface FrozenScope {
  management_scope_uid: string;
  canal_uid: string;
  canal_name: string;
  organization_unit_uid: string;
  organization_name: string;
  range_mode: string;
  start_stake_text: string | null;
  end_stake_text: string | null;
  description: string | null;
}

export interface SurveyTaskDetail extends SurveyTask {
  coverage: Record<string, { outcome: string; notes: string }>;
  can_confirm_scope: boolean;
  selected_management_scope_uids: string[];
  frozen_scopes: FrozenScope[];
  form_codes: string[];
  engineering_asset_uids: string[] | null;
  assignee_username: string | null;
  master_data_version: string;
  master_contract_sha256: string;
  form_contract_version: string;
}

export interface SurveyTaskPayload {
  project_uid: string;
  survey_batch_uid: string;
  task_name: string;
  notes?: string | null;
  target_unit_type: TaskTargetType;
  target_master_key: string;
  selected_management_scope_uids: string[];
  parent_task_uid?: string | null;
  assignee_username?: string | null;
  form_codes?: string[] | null;
  engineering_asset_uids?: string[] | null;
  draft?: boolean;
}

export interface EngineeringAsset {
  engineering_asset_uid: string;
  asset_name: string | null;
  asset_type: string | null;
  business_code: string | null;
  organization_unit_uid: string | null;
  canal_unit_uid: string | null;
}

export async function listTaskAssets(taskUid: string, params: { scope_uid?: string; form_code?: string; search?: string } = {}) {
  return (await api.get<EngineeringAsset[]>(`/survey-tasks/${taskUid}/engineering-assets`, { params: { ...params, limit: 100 } })).data;
}

export async function previewTaskAssets(payload: SurveyTaskPayload, search: string) {
  return (await api.post<EngineeringAsset[]>("/survey-tasks/engineering-candidates", payload, { params: { search } })).data;
}

export interface SurveyTaskPage {
  items: SurveyTask[];
  total: number;
  limit: number;
  offset: number;
  summary: SurveyTaskSummary;
}

export interface SurveyTaskSummary {
  total: number;
  draft: number;
  in_progress: number;
  pending_close: number;
  issued: number;
  downloaded: number;
  result_received: number;
  closed: number;
  cancelled: number;
}

export interface SurveyTaskQuery {
  project_uid?: string;
  survey_batch_uid?: string;
  status?: string;
  source_channel?: "web_center" | "desktop_handover";
  keyword?: string;
  limit?: number;
  offset?: number;
}

export interface DesktopDatabaseHandoverReport {
  source_filename: string;
  database_sha256: string;
  discovered_tasks: number;
  imported_tasks: number;
  existing_tasks: number;
  conflict_tasks: number;
  created_projects: number;
  created_batches: number;
  imported_task_uids: string[];
  issues: string[];
}

export async function listSurveyTasks(params: SurveyTaskQuery = {}): Promise<SurveyTaskPage> {
  const response = await api.get<SurveyTaskPage>("/survey-tasks", { params });
  return response.data;
}

export async function getSurveyTask(taskUid: string): Promise<SurveyTaskDetail> {
  const response = await api.get<SurveyTaskDetail>(`/survey-tasks/${taskUid}`);
  return response.data;
}

export async function createSurveyTask(payload: SurveyTaskPayload): Promise<SurveyTaskDetail> {
  const response = await api.post<SurveyTaskDetail>("/survey-tasks", payload);
  return response.data;
}

export async function importExistingSurveyTask(file: File): Promise<SurveyTaskDetail> {
  const form = new FormData();
  form.append("file", file);
  const response = await api.post<SurveyTaskDetail>("/survey-tasks/import-existing", form, { timeout: 0 });
  return response.data;
}

export async function handoverDesktopDatabase(file: File): Promise<DesktopDatabaseHandoverReport> {
  const form = new FormData();
  form.append("file", file);
  const response = await api.post<DesktopDatabaseHandoverReport>(
    "/survey-tasks/handover-desktop-database",
    form,
    { timeout: 0 },
  );
  return response.data;
}

export async function updateTaskAssignee(taskUid: string, username: string | null): Promise<SurveyTaskDetail> {
  return (await api.patch(`/survey-tasks/${taskUid}/assignee`, { username })).data;
}

export async function transitionSurveyTask(taskUid: string, action: TaskAction): Promise<SurveyTask> {
  const response = await api.post<SurveyTask>(`/survey-tasks/${taskUid}/${action}`);
  return response.data;
}

export async function downloadSurveyTask(task: SurveyTask): Promise<void> {
  const response = await api.get<Blob>(`/survey-tasks/${task.task_uid}/download`, {
    responseType: "blob",
  });
  const url = URL.createObjectURL(response.data);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${task.batch_code}_${task.organization_name}_${task.task_name}_${task.task_uid.slice(0, 8)}.ydtask`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
