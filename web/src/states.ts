const STATUSES: Record<string, string> = {
  new: "New",
  untriaged: "Not assessed yet",
  open: "Open",
  worse: "Worse",
  returned: "Returned",
  resolved: "Resolved",
};

export function statusWord(status: string): string {
  return Object.hasOwn(STATUSES, status)
    ? (STATUSES[status] as string)
    : status;
}
