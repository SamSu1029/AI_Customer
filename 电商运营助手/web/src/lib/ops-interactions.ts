/** Normalize only editable list fields at submission, never while the user is typing. */
export function normalizeApprovalDraft(draft: Record<string, unknown>): Record<string, unknown> {
  const result = structuredClone(draft);
  const normalize = (value: unknown, fields: string[]) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return;
    const row = value as Record<string, unknown>;
    for (const field of fields) {
      if (Array.isArray(row[field])) {
        row[field] = (row[field] as unknown[]).map(item => typeof item === "string" ? item.trim() : item)
          .filter(item => item !== "");
      }
    }
  };
  normalize(result.diagnosis, ["audience_insights", "pain_points", "selling_point_analysis", "risks", "recommendations"]);
  if (Array.isArray(result.creative_plans)) {
    result.creative_plans.forEach(plan => normalize(plan, ["proof_points"]));
  }
  return result;
}

export function formResult(response: { ok: boolean; status: number; url: string }, origin: string) {
  const destination = new URL(response.url, origin);
  if (response.status === 401 || destination.pathname.startsWith("/login")) {
    return { error: "登录已过期，输入内容已保留。请在新窗口重新登录后再提交。", expired: true, href: null };
  }
  if (!response.ok || destination.searchParams.get("result") === "failed" || destination.origin !== origin) {
    return { error: "操作未成功，请检查输入与权限后重试。输入内容已保留。", expired: false, href: null };
  }
  return { error: null, expired: false, href: destination.pathname + destination.search + destination.hash };
}
