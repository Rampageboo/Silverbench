import type { useReviewHistory } from "./reviewHistory";

export function ReviewHistoryPicker({
  history, busy
}: {
  history: ReturnType<typeof useReviewHistory>;
  busy: boolean;
}) {
  return (
    <div className="ai-actions">
      {history.rows.length ? (
        <label>
          Saved AI reviews
          <select
            aria-label="Saved AI reviews"
            value={history.selected?.id ?? ""}
            disabled={busy}
            onChange={(event) => history.select(event.target.value)}
          >
            {history.rows.map((row, index) => (
              <option key={row.id} value={row.id}>
                {index === 0 ? "Latest" : `#${index + 1}`} · {row.model}
                {row.record.result?.review_status === "rejected" ? " (rejected)" : ""}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {history.loading ? <span role="status">Loading saved AI reviews…</span> : null}
      {history.error ? <span className="ui-error" role="alert">{history.error}</span> : null}
      {!history.ready && history.error ? (
        <button type="button" disabled={history.loading} onClick={history.retry}>Retry loading reviews</button>
      ) : null}
      {history.before !== null ? (
        <button type="button" disabled={busy || history.loading} onClick={() => void history.older()}>
          Load older reviews
        </button>
      ) : null}
    </div>
  );
}
