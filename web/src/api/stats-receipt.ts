// Receipt times belong to the connection, not a page that may be unmounted.
// A repeated server sample does not make an old capture report fresh again.
const receipts = new Map<number, number>();

export function recordStatsReceipt(stats: {
  service?: { last_updated?: number };
}) {
  const updated = stats?.service?.last_updated;
  if (!updated || receipts.has(updated)) return;
  receipts.set(updated, performance.now());
  if (receipts.size > 16) receipts.delete(receipts.keys().next().value!);
}

export function getStatsReceipt(updated: number | undefined) {
  return updated ? receipts.get(updated) : undefined;
}

export function resetStatsReceipts() {
  receipts.clear();
}
