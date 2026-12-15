import { api } from "./http";

export const businessRoleLabels = {
  center: "中心分管领导",
  team_lead: "专班组长",
  team_member: "专班成员",
  department_head: "处级负责人",
  office_head: "所级负责人",
  surveyor: "调查人员",
  reader: "查阅人员",
};

export type BusinessRole = keyof typeof businessRoleLabels;

export interface Grant {
  id: number;
  username: string;
  display_name: string;
  role: BusinessRole;
  unit_uid: string | null;
  granted_at: string;
  revoked_at: string | null;
  can_revoke: boolean;
}

export async function listGrants(projectUid: string): Promise<Grant[]> {
  return (await api.get("/business/grants", { params: { project_uid: projectUid || undefined } })).data;
}

export async function saveTeam(projectUid: string, name: string): Promise<void> {
  await api.put(`/business/projects/${projectUid}/team`, { name });
}

export async function saveGrant(payload: object, createAccount: boolean): Promise<void> {
  await api.post(createAccount ? "/business/accounts" : "/business/grants", payload);
}

export async function revokeGrant(id: number): Promise<void> {
  await api.post(`/business/grants/${id}/revoke`);
}

export interface Person {
  user_uid: string; username: string; display_name: string; department_uid: string | null;
  standing_duty?: import("./auth").StandingDuty | null;
}
export interface GrantReport extends Partial<Person> { role?: BusinessRole; unit_uid?: string | null; status: string; reason?: string }
export async function findPersonnel(params: object): Promise<Person[]> {
  return (await api.get<Person[]>("/business/personnel", { params })).data;
}
export async function batchGrant(payload: object): Promise<GrantReport[]> {
  return (await api.post<GrantReport[]>("/business/grants/batch", payload)).data;
}
export async function copyGrants(source: string, target: string, confirm: boolean): Promise<GrantReport[]> {
  return (await api.post<GrantReport[]>("/business/grants/copy", {
    source_project_uid: source, target_project_uid: target, confirm,
  })).data;
}
export async function inviteForProject(payload: object): Promise<{ code: string }> {
  return (await api.post("/business/invites", payload)).data;
}
