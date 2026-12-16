import type { UserAccount, WorkspaceAccess } from "@/types";
import { cache } from "react";
import { getCurrentUser, getWorkspaces } from "@/lib/api";
import { getActiveWorkspaceId, getAuthToken } from "@/lib/session";

export const getWorkspaceView = cache(async (): Promise<{ user: UserAccount | null; workspaces: WorkspaceAccess[]; workspace: WorkspaceAccess | null; error: string | null }> => {
  const token = await getAuthToken();
  if (!token) return { user: null, workspaces: [], workspace: null, error: null };
  const [user, workspaces, selected] = await Promise.allSettled([getCurrentUser(token), getWorkspaces(), getActiveWorkspaceId()]);
  const available = workspaces.status === "fulfilled" ? workspaces.value : [];
  const id = selected.status === "fulfilled" ? selected.value : null;
  return {
    user: user.status === "fulfilled" ? user.value : null,
    workspaces: available,
    workspace: available.find(w => w.workspace.id === id) ?? available[0] ?? null,
    error: workspaces.status === "rejected" ? "工作空间加载失败，请刷新重试。" : null,
  };
});
