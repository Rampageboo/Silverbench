import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  GalleryApiError,
  galleryApi,
  type AssetQuery,
  type GalleryAssetDetail,
  type GalleryAssetSummary,
  type GalleryPrompts,
  type GalleryStatus,
  type PromptOptions
} from "./galleryApi";
import { isDefaultPromptOptions, jobsSignature } from "./galleryDomain";

const POLL_MS = 2500;

function isAbort(error: unknown) {
  return error instanceof DOMException && error.name === "AbortError";
}

export function errorText(error: unknown): string {
  if (error instanceof GalleryApiError) {
    return typeof error.detail === "string" ? error.detail : error.message;
  }
  // fetch() rejects with a bare TypeError when nothing is listening.
  if (error instanceof TypeError) return `Backend not running or unreachable (${error.message})`;
  return error instanceof Error ? error.message : String(error);
}

export type StatusState = {
  status: GalleryStatus | null;
  error: unknown;
  /** Bumps whenever jobs advance/finish or the asset total changes. */
  changeToken: number;
  refresh: () => void;
};

/** Polls /status while the page is visible and reports job/total changes. */
export function useGalleryStatus(active: boolean): StatusState {
  const [status, setStatus] = useState<GalleryStatus | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [changeToken, setChangeToken] = useState(0);
  const signatureRef = useRef("");
  const [kick, setKick] = useState(0);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer = 0;
    const controller = new AbortController();

    async function tick() {
      try {
        const next = await galleryApi.status(controller.signal);
        if (cancelled) return;
        setStatus(next);
        setError(null);
        const signature = jobsSignature(next.jobs, next.total);
        if (signature !== signatureRef.current) {
          // The first load is not a "change"; consumers load on their own.
          if (signatureRef.current) setChangeToken((value) => value + 1);
          signatureRef.current = signature;
        }
      } catch (err) {
        if (cancelled || isAbort(err)) return;
        setError(err);
      }
      if (!cancelled) timer = window.setTimeout(tick, POLL_MS);
    }

    void tick();
    return () => {
      cancelled = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [active, kick]);

  const refresh = useCallback(() => setKick((value) => value + 1), []);
  return { status, error, changeToken, refresh };
}

export const ASSET_CHUNK = 200;
const SUMMARY_CACHE_CHUNKS = 8;

export type AssetWindow = {
  /** Total matching assets, null until the first chunk of this query arrives. */
  total: number | null;
  error: unknown;
  loading: boolean;
  /** Summary at a list position, or undefined if that chunk is not loaded yet. */
  getItem: (index: number) => GalleryAssetSummary | undefined;
  /** ID of a previously visited position, even after its summary was evicted. */
  getId: (index: number) => string | undefined;
  /** Position of a previously visited asset in the current query, or -1. */
  indexOf: (id: string) => number;
  /** Bumps whenever loaded data changes (for dependent effects). */
  version: number;
};

/**
 * Loads the assets of one query in fixed chunks, only around `range` (what
 * the virtual grid renders) plus one chunk ahead. A query change drops
 * everything and aborts in-flight requests; `refreshToken` re-reads the chunks
 * in view and forgets the rest, because inserts shift offsets.
 */
export function useAssetWindow(
  query: Omit<AssetQuery, "offset" | "limit">,
  range: { start: number; end: number },
  enabled: boolean,
  refreshToken: number
): AssetWindow {
  const key = JSON.stringify(query);
  const chunksRef = useRef(new Map<number, GalleryAssetSummary[]>());
  const idsRef = useRef(new Map<number, string[]>());
  const positionsRef = useRef(new Map<string, number>());
  const neededRef = useRef(new Set([0]));
  const visibleRef = useRef([0]);
  const failuresRef = useRef(new Map<number, unknown>());
  const pendingRef = useRef(new Map<number, AbortController>());
  const generationRef = useRef(0);
  const [total, setTotal] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [version, setVersion] = useState(0);
  const [pendingCount, setPendingCount] = useState(0);

  const abortAll = useCallback(() => {
    for (const controller of pendingRef.current.values()) controller.abort();
    pendingRef.current.clear();
    setPendingCount(0);
  }, []);

  const forgetIds = useCallback((chunk: number) => {
    idsRef.current.get(chunk)?.forEach((id, offset) => {
      const position = chunk * ASSET_CHUNK + offset;
      if (positionsRef.current.get(id) === position) positionsRef.current.delete(id);
    });
    idsRef.current.delete(chunk);
  }, []);

  const evictSummaries = useCallback(() => {
    const keep = neededRef.current;
    const budget = Math.max(SUMMARY_CACHE_CHUNKS, keep.size);
    for (const chunk of chunksRef.current.keys()) {
      if (chunksRef.current.size <= budget) break;
      if (!keep.has(chunk)) chunksRef.current.delete(chunk);
    }
  }, []);

  const syncVisibleError = useCallback(() => {
    const hit = visibleRef.current.find((chunk) => failuresRef.current.has(chunk));
    setError(hit === undefined ? null : failuresRef.current.get(hit));
  }, []);

  const load = useCallback(
    (chunk: number) => {
      if (pendingRef.current.has(chunk)) return;
      const generation = generationRef.current;
      const controller = new AbortController();
      pendingRef.current.set(chunk, controller);
      setPendingCount(pendingRef.current.size);
      galleryApi
        .assets(
          { ...(JSON.parse(key) as AssetQuery), offset: chunk * ASSET_CHUNK, limit: ASSET_CHUNK },
          controller.signal
        )
        .then((result) => {
          if (generation !== generationRef.current || controller.signal.aborted ||
              pendingRef.current.get(chunk) !== controller) return;
          chunksRef.current.delete(chunk);
          chunksRef.current.set(chunk, result.items);
          forgetIds(chunk);
          const ids = result.items.map((item, offset) => {
            positionsRef.current.set(item.id, chunk * ASSET_CHUNK + offset);
            return item.id;
          });
          idsRef.current.set(chunk, ids);
          evictSummaries();
          setTotal(result.total);
          failuresRef.current.delete(chunk);
          syncVisibleError();
          setVersion((value) => value + 1);
        })
        .catch((err) => {
          if (!isAbort(err) && !controller.signal.aborted && generation === generationRef.current &&
              pendingRef.current.get(chunk) === controller) {
            failuresRef.current.set(chunk, err);
            syncVisibleError();
          }
        })
        .finally(() => {
          if (pendingRef.current.get(chunk) === controller) pendingRef.current.delete(chunk);
          if (generation === generationRef.current) setPendingCount(pendingRef.current.size);
        });
    },
    [evictSummaries, forgetIds, key, syncVisibleError]
  );

  const neededChunks = useCallback(() => {
    const last = Math.max(range.start, range.end - 1);
    const first = Math.floor(range.start / ASSET_CHUNK);
    const lastVisible = Math.floor(last / ASSET_CHUNK);
    const limit = total === null ? first : Math.max(0, Math.ceil(total / ASSET_CHUNK) - 1);
    const chunks: number[] = [];
    for (let chunk = first; chunk <= Math.min(lastVisible + 1, limit); chunk += 1) chunks.push(chunk);
    if (!chunks.length) return { all: [0], visible: [0] };
    return { all: chunks, visible: chunks.filter((chunk) => chunk <= lastVisible) };
  }, [range.end, range.start, total]);

  // New query: start over.
  useEffect(() => {
    generationRef.current += 1;
    abortAll();
    chunksRef.current = new Map();
    idsRef.current = new Map();
    positionsRef.current = new Map();
    neededRef.current = new Set([0]);
    visibleRef.current = [0];
    failuresRef.current.clear();
    setTotal(null);
    setError(null);
    setVersion((value) => value + 1);
  }, [abortAll, key]);

  // Load what the grid needs.
  useEffect(() => {
    if (!enabled) {
      if (pendingRef.current.size) abortAll();
      return;
    }
    const { all, visible } = neededChunks();
    const needed = new Set(all);
    neededRef.current = needed;
    visibleRef.current = visible;
    for (const chunk of failuresRef.current.keys()) {
      if (!needed.has(chunk)) failuresRef.current.delete(chunk);
    }
    syncVisibleError();
    for (const [chunk, controller] of pendingRef.current) {
      if (needed.has(chunk)) continue;
      controller.abort();
      pendingRef.current.delete(chunk);
    }
    setPendingCount(pendingRef.current.size);
    for (const chunk of needed) {
      const items = chunksRef.current.get(chunk);
      if (items) {
        chunksRef.current.delete(chunk);
        chunksRef.current.set(chunk, items); // touch recently used summaries
      } else if (!failuresRef.current.has(chunk)) {
        load(chunk);
      }
    }
    evictSummaries();
  }, [abortAll, enabled, evictSummaries, key, load, neededChunks, syncVisibleError, version]);

  // Refresh: re-read the chunks in view, forget the others.
  useEffect(() => {
    if (!enabled || !refreshToken) return;
    const { all, visible } = neededChunks();
    const keep = new Set(all);
    neededRef.current = keep;
    visibleRef.current = visible;
    // The display can retain its last images during a retry, but inherited
    // positions must not be used for a new range selection after a rescan.
    for (const chunk of chunksRef.current.keys()) if (!keep.has(chunk)) chunksRef.current.delete(chunk);
    idsRef.current.clear();
    positionsRef.current.clear();
    failuresRef.current.clear();
    setError(null);
    generationRef.current += 1;
    abortAll();
    for (const chunk of keep) load(chunk);
    // Only a refresh request should trigger this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshToken]);

  useEffect(() => abortAll, [abortAll]);

  const getItem = useCallback(
    (index: number) => chunksRef.current.get(Math.floor(index / ASSET_CHUNK))?.[index % ASSET_CHUNK],
    // version: chunks are read from a ref; consumers re-render through it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version]
  );

  const getId = useCallback(
    (index: number) => idsRef.current.get(Math.floor(index / ASSET_CHUNK))?.[index % ASSET_CHUNK],
    []
  );
  const indexOf = useCallback((id: string) => positionsRef.current.get(id) ?? -1, []);
  const loading = pendingCount > 0;
  return useMemo(() => ({ total, error, loading, getItem, getId, indexOf, version }),
    [total, error, loading, getItem, getId, indexOf, version]);
}

/**
 * Full detail for the focused asset. `refreshToken` re-reads the record (for
 * example after a job finished) without touching any unsaved draft, which the
 * page keeps separately.
 */
export function useAssetDetail(id: string | null, refreshToken: number) {
  const [asset, setAsset] = useState<GalleryAssetDetail | null>(null);
  const [failure, setFailure] = useState<{ id: string; error: unknown } | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!id) {
      setAsset(null);
      setFailure(null);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setFailure(null);
    setAsset((current) => (current?.id === id ? current : null));
    galleryApi
      .asset(id, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted && result.id === id) setAsset(result);
      })
      .catch((err) => {
        if (!controller.signal.aborted && !isAbort(err)) setFailure({ id, error: err });
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [id, refreshToken]);

  return { asset: asset?.id === id ? asset : null, setAsset,
    error: failure?.id === id ? failure.error : null, loading };
}

/**
 * Prompts rendered with the current mode/thresholds. Pure computation on the
 * backend: changing options never re-runs tagging.
 */
export function usePromptPreview(asset: GalleryAssetDetail | null, options: PromptOptions) {
  type PreviewResult = { key: string; prompts: GalleryPrompts | null; error: unknown };
  const [preview, setPreview] = useState<PreviewResult | null>(null);
  const optionsKey = JSON.stringify(options);
  const useDefault = isDefaultPromptOptions(options);
  const assetId = asset?.id ?? null;
  const assetVersion = asset ? `${asset.id}:${asset.modifiedAt}:${JSON.stringify(asset.userEdits)}` : "";
  const requestKey = `${assetVersion}:${optionsKey}`;

  useEffect(() => {
    if (!assetId || useDefault) {
      setPreview(null);
      return;
    }
    const controller = new AbortController();
    galleryApi
      .preview(assetId, JSON.parse(optionsKey) as PromptOptions, controller.signal)
      .then((prompts) => {
        if (!controller.signal.aborted) setPreview({ key: requestKey, prompts, error: null });
      })
      .catch((err) => {
        if (!controller.signal.aborted && !isAbort(err)) setPreview({ key: requestKey, prompts: null, error: err });
      });
    return () => controller.abort();
  }, [assetId, optionsKey, requestKey, useDefault]);

  if (!asset) return { prompts: null, error: null };
  if (useDefault) return { prompts: asset.prompts, error: null };
  return preview?.key === requestKey ? preview : { prompts: null, error: null };
}
