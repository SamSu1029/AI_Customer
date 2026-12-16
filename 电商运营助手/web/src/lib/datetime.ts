/** MySQL 返回的无时区业务时间按 UTC 解释，避免浏览器误当作本地时间。 */
export function parseApiDateTime(value: string): Date {
  const hasTime = /[T ]\d{2}:\d{2}/.test(value);
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
  return new Date(hasTime && !hasZone ? `${value.replace(" ", "T")}Z` : value);
}
