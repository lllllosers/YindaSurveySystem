import { api } from "./http";

export type UserRole =
  | "admin"
  | "manager"
  | "reviewer"
  | "viewer"
  | "participant";

export const standingDutyLabels = { center: "中心分管领导", department_head: "处级负责人", office_head: "所级负责人", staff: "普通工作人员" };
export type StandingDuty = keyof typeof standingDutyLabels;
export interface PersonProfile {
  gender?: "male" | "female" | "undisclosed" | null;
  department_uid?: string | null;
  job_title?: string | null;
  phone?: string | null;
  standing_duty?: StandingDuty | null;
  requested_duty?: StandingDuty | null;
}
export interface Department { uid: string; name: string; kind: "headquarters" | "department" | "office" }
export interface InvitationPolicy {
  department_uid?: string | null;
  standing_duty?: StandingDuty | null;
  project_uid?: string | null;
  project_role?: import("./business").BusinessRole | null;
  project_unit_uid?: string | null;
}

export interface CurrentUser extends PersonProfile {
  user_uid: string;
  username: string;
  display_name: string;
  role: UserRole;
  is_active: boolean;
  office_scope_uid: string | null;
  last_login_at: string | null;
  created_at: string;
  permissions: string[];
  business_roles?: import("./business").BusinessRole[];
  assignments?: { project_uid: string; project_name: string; role: import("./business").BusinessRole; unit_uid: string | null }[];
}

export interface UserRecord extends PersonProfile {
  user_uid: string;
  username: string;
  display_name: string;
  role: UserRole;
  is_active: boolean;
  is_approved: boolean;
  office_scope_uid: string | null;
  last_login_at: string | null;
  created_at: string;
}

export interface RegistrationInvite extends InvitationPolicy {
  invite_uid: string;
  code_prefix: string;
  label: string;
  role: Exclude<UserRole, "admin">;
  office_scope_uid: string | null;
  max_uses: number;
  used_count: number;
  expires_at: string;
  revoked_at: string | null;
  created_by_username: string;
  created_at: string;
}

export interface CreatedInvite extends RegistrationInvite {
  code: string;
}

export async function login(
  username: string,
  password: string,
): Promise<CurrentUser> {
  const response = await api.post<{
    user: CurrentUser;
    csrf_token: string;
  }>(
    "/auth/login",
    {
      username,
      password,
    },
  );

  return response.data.user;
}

export async function register(payload: PersonProfile & {
  username: string;
  display_name: string;
  password: string;
  invite_code?: string;
}): Promise<{ active: boolean; message: string }> {
  return (await api.post<{ active: boolean; message: string }>("/auth/register", payload)).data;
}

export async function listInvites(): Promise<RegistrationInvite[]> {
  return (await api.get<RegistrationInvite[]>("/users/invites")).data;
}

export async function createInvite(payload: InvitationPolicy & {
  label: string;
  role: Exclude<UserRole, "admin">;
  max_uses: number;
  valid_days: number;
  office_scope_uid: string | null;
}): Promise<CreatedInvite> {
  return (await api.post<CreatedInvite>("/users/invites", payload)).data;
}

export async function revokeInvite(inviteUid: string): Promise<RegistrationInvite> {
  return (await api.post<RegistrationInvite>(`/users/invites/${inviteUid}/revoke`)).data;
}

export async function getMe(): Promise<CurrentUser> {
  const response = await api.get<CurrentUser>(
    "/auth/me",
  );
  return response.data;
}

export async function refreshCsrf(): Promise<void> {
  await api.get(
    "/auth/csrf",
  );
}

export async function logout(): Promise<void> {
  await api.post(
    "/auth/logout",
  );
}

export async function listUsers(): Promise<UserRecord[]> {
  const response = await api.get<UserRecord[]>(
    "/users",
  );
  return response.data;
}

export async function createUser(
  payload: PersonProfile & {
    username: string;
    display_name: string;
    password: string;
    role: UserRole;
    is_active: boolean;
    office_scope_uid: string | null;
  },
): Promise<UserRecord> {
  const response = await api.post<UserRecord>(
    "/users",
    payload,
  );
  return response.data;
}

export async function approveUsers(
  userUids: string[],
  role: Exclude<UserRole, "admin">,
  officeScopeUid: string | null = null,
  policy: InvitationPolicy = {},
): Promise<UserRecord[]> {
  const response = await api.post<UserRecord[]>("/users/batch-approve", {
    user_uids: userUids,
    role,
    office_scope_uid: officeScopeUid,
    ...policy,
  });
  return response.data;
}

export async function dismissPendingUsers(userUids: string[]): Promise<number> {
  const response = await api.post<{ dismissed: number }>("/users/batch-dismiss", {
    user_uids: userUids,
  });
  return response.data.dismissed;
}

export async function updateUser(
  userUid: string,
  payload: PersonProfile & Partial<{
    display_name: string;
    role: UserRole;
    is_active: boolean;
    office_scope_uid: string | null;
  }>,
): Promise<UserRecord> {
  const response = await api.patch<UserRecord>(
    `/users/${userUid}`,
    payload,
  );
  return response.data;
}

export async function deleteUser(userUid: string): Promise<void> {
  await api.delete(`/users/${userUid}`);
}

export async function resetUserPassword(
  userUid: string,
  newPassword: string,
): Promise<void> {
  await api.post(
    `/users/${userUid}/reset-password`,
    {
      new_password: newPassword,
    },
  );
}

export async function revokeUserSessions(
  userUid: string,
): Promise<void> {
  await api.post(
    `/users/${userUid}/revoke-sessions`,
  );
}

export async function listDepartments(publicRegistration = false): Promise<Department[]> {
  return (await api.get<Department[]>(publicRegistration ? "/auth/registration-departments" : "/auth/departments")).data;
}

export async function saveMyProfile(payload: Pick<PersonProfile, "gender" | "phone">): Promise<CurrentUser> {
  return (await api.patch<CurrentUser>("/auth/me", payload)).data;
}

export async function changePassword(current: string, next: string): Promise<void> {
  await api.post("/auth/change-password", { current_password: current, new_password: next });
}

export interface RosterRow { row: number; username: string; display_name: string; department: string; status: string; reason?: string }
export async function importRoster(file: File, confirm: boolean): Promise<RosterRow[]> {
  const data = new FormData();
  data.append("file", file);
  return (await api.post<RosterRow[]>("/users/roster", data, { params: { confirm } })).data;
}
