import { api } from "./http";

export interface Todo { title: string; path: string }
export interface Notice extends Todo { id: number; read: boolean; created_at: string }

export async function listTodos(): Promise<Todo[]> {
  return (await api.get<{ items: Todo[] }>("/collaboration/todos")).data.items;
}

export async function listNotices(): Promise<{ unread: number; items: Notice[] }> {
  return (await api.get("/collaboration/notices")).data;
}

export async function markRead(id?: number): Promise<void> {
  await api.post("/collaboration/notices/read", {}, { params: { notice_id: id } });
}
