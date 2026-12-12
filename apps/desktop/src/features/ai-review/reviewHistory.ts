import { useCallback, useEffect, useState } from "react";
import { aiRequest, type AiRecord } from "./aiApi";

type Page = { requests: AiRecord[]; next_before: number | null };
type Selector =
  | { workspaceRoot: string; filename: string }
  | { assetId: string };

export function historyPath(selector: Selector, before?: number) {
  const box = "workspaceRoot" in selector;
  const params = new URLSearchParams(
    box
      ? { workspace_root: selector.workspaceRoot, filename: selector.filename }
      : { asset_id: selector.assetId }
  );
  if (before !== undefined) params.set("before", String(before));
  return "/history/" + (box ? "box-reviews?" : "captions?") + params;
}

export function useReviewHistory(selector: Selector) {
  const path = historyPath(selector);
  const [rows, setRows] = useState<AiRecord[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [before, setBefore] = useState<number | null>(null);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshToken, setRefreshToken] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    aiRequest<Page>(path, undefined, controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        setRows(page.requests);
        setBefore(page.next_before);
        setReady(true);
        setError("");
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(String(reason));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, refreshToken]);

  const remember = useCallback((record: AiRecord, select = true) => {
    setRows((current) =>
      current.some((row) => row.id === record.id)
        ? current.map((row) => (row.id === record.id ? record : row))
        : [record, ...current]
    );
    if (select) setSelectedId(record.id);
  }, []);

  async function older() {
    if (before === null || loading) return;
    setLoading(true);
    setError("");
    try {
      const page = await aiRequest<Page>(historyPath(selector, before));
      setRows((current) => {
        const known = new Set(current.map((row) => row.id));
        return [...current, ...page.requests.filter((row) => !known.has(row.id))];
      });
      setBefore(page.next_before);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setLoading(false);
    }
  }

  function retry() {
    setLoading(true);
    setError("");
    setRefreshToken((value) => value + 1);
  }

  return {
    rows, selected: rows.find((row) => row.id === selectedId) ?? rows[0] ?? null,
    before, ready, loading, error, remember, older, retry, select: setSelectedId
  };
}
