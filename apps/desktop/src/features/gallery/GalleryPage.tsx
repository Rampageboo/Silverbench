import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useToast } from "../../components/useToast";
import { aiRequest } from "../ai-review/aiApi";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import type { LoraTab } from "../../types/tools";
import {
  IconDownload,
  IconEye,
  IconEyeOff,
  IconFolderPlus,
  IconGallery,
  IconRefresh,
  IconSearch,
  IconSliders,
  IconSparkle
} from "../../ui/icons";
import {
  GalleryApiError,
  galleryApi,
  type AssetQuery,
  type GalleryJob,
  type PromptOptions,
  type TrainingSplitOptions,
  type LoraWorkspace
} from "./galleryApi";
import {
  AddRootDialog,
  BatchEditDialog,
  ExportDialog,
  ImageViewer,
  NewCollectionDialog,
  RulesDialog,
  SummaryDialog
} from "./GalleryDialogs";
import { CharacterRenderDialog } from "./CharacterRenderDialog";
import { CharacterDatasetDialog } from "./CharacterDatasetDialog";
import { DatasetArchiveDialog, type ArchiveOperation } from "./DatasetArchiveDialog";
import { GalleryDetail } from "./GalleryDetail";
import { LoraReviewPanel, REVIEW_LABELS } from "./LoraReviewPanel";
import { TrainingPreflightDialog } from "./TrainingPreflightDialog";
import { LoraWorkspaceDialog } from "./LoraWorkspaceDialog";
import { GRID_GAP, GRID_PADDING, GalleryGrid } from "./GalleryGrid";
import { GalleryNav, type GalleryFilters } from "./GalleryNav";
import {
  DEFAULT_RULES,
  buildPromptOptions,
  collectLocationSelection,
  draftFromAsset,
  draftPatch,
  isActiveJob,
  parsePersonalTags,
  shouldObscure,
  type AssetDraft,
  type GalleryMode,
  type GalleryRules
} from "./galleryDomain";
import { errorText, useAssetDetail, useAssetWindow, useGalleryStatus, usePromptPreview } from "./useGallery";
import { useVirtualGrid } from "../image-pool/virtualGrid";
import "./gallery.css";

type Props = { active?: boolean; onReady?: () => void; mode?: GalleryMode; loraStage?: LoraTab };

const PREFS_KEY = "ywb.gallery.prefs";

type Prefs = { mode: GalleryMode; rules: GalleryRules; revealAll: boolean; tileSize: number };

function readPrefs(): Prefs {
  const fallback: Prefs = { mode: "prompt", rules: DEFAULT_RULES, revealAll: false, tileSize: 132 };
  try {
    const stored = JSON.parse(window.localStorage.getItem(PREFS_KEY) || "{}") as Partial<Prefs>;
    return {
      mode: stored.mode === "train" ? "train" : "prompt",
      rules: { ...DEFAULT_RULES, ...(stored.rules ?? {}) },
      revealAll: stored.revealAll === true,
      tileSize:
        typeof stored.tileSize === "number" ? Math.min(240, Math.max(88, stored.tileSize)) : fallback.tileSize
    };
  } catch {
    return fallback;
  }
}

type DialogState =
  | { kind: "add-root" }
  | { kind: "new-collection" }
  | { kind: "rules" }
  | { kind: "character-render" }
  | { kind: "character-dataset" }
  | { kind: "archive"; operation: ArchiveOperation }
  | { kind: "training-preflight" }
  | { kind: "lora-workspace" }
  | { kind: "batch" }
  | { kind: "summary"; ids: string[]; options: PromptOptions }
  | { kind: "export"; ids: string[]; options: PromptOptions }
  | null;

function isTypingTarget(target: EventTarget | null) {
  const element = target as HTMLElement | null;
  const tag = element?.tagName?.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || Boolean(element?.isContentEditable);
}

export function GalleryPage({ active = true, onReady, mode: moduleMode, loraStage }: Props) {
  const { showToast } = useToast();
  const [prefs, setPrefs] = useState<Prefs>(readPrefs);
  const mode = moduleMode ?? prefs.mode;
  const reviewDesk = loraStage === "lora-labels";
  const [reviewFilter, setReviewFilter] = useState<NonNullable<AssetQuery["review"]> | "">("");
  const [editingReviewCaption, setEditingReviewCaption] = useState(false);
  const [trainingSplit, setTrainingSplit] = useState<TrainingSplitOptions>({ validationFraction: 0, splitSeed: "silverbench" });
  const [loraWorkspace, setLoraWorkspace] = useState<LoraWorkspace>();
  const showReviewEvidence = reviewDesk && !editingReviewCaption;
  const initialTrainingRoot = useRef(false);
  const statusState = useGalleryStatus(active);
  const { status } = statusState;

  useEffect(() => {
    if (!active || !loraStage || loraWorkspace) return;
    const folder = window.localStorage.getItem("silverbench.loraWorkspace");
    if (!folder) return;
    const controller = new AbortController();
    galleryApi.openLoraWorkspace(folder, controller.signal).then(setLoraWorkspace).catch(() => {});
    return () => controller.abort();
  }, [active, loraStage, loraWorkspace]);

  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search.trim(), 300);
  const [filters, setFilters] = useState<GalleryFilters>({
    rootId: undefined,
    collection: undefined,
    minRating: 0,
    hasMetadata: undefined,
    needsReverse: false
  });
  const [listToken, setListToken] = useState(0);
  const [detailToken, setDetailToken] = useState(0);
  const [focus, setFocus] = useState<{ id: string; index: number } | null>(null);
  const focusedId = focus?.id ?? null;
  /** Keyboard moved onto a position whose chunk is still loading. */
  const [pendingFocusIndex, setPendingFocusIndex] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [selectingLocation, setSelectingLocation] = useState(false);
  const locationRequest = useRef<AbortController | null>(null);
  const selectionRootId = active && loraStage === "lora-train" ? filters.rootId : undefined;
  const selectionRootRef = useRef(selectionRootId);
  selectionRootRef.current = selectionRootId;
  const anchorIndexRef = useRef<number | null>(null);
  const [drafts, setDrafts] = useState<Record<string, AssetDraft>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [revealed, setRevealed] = useState<Set<string>>(() => new Set());
  const [dialog, setDialog] = useState<DialogState>(null);
  const [viewerOpen, setViewerOpen] = useState(false);
  const readyRef = useRef(false);

  useEffect(() => {
    try {
      window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    } catch {
      // preference only
    }
  }, [prefs]);

  useEffect(() => {
    setSelectingLocation(false);
    return () => {
      locationRequest.current?.abort();
      locationRequest.current = null;
    };
  }, [selectionRootId]);

  useEffect(() => {
    if (!active || moduleMode !== "train" || !status || initialTrainingRoot.current) return;
    initialTrainingRoot.current = true;
    const recentTraining = status.roots.filter((root) => root.source === "Blender training renders").at(-1);
    if (recentTraining) setFilters((value) => value.rootId ? value : { ...value, rootId: recentTraining.id });
  }, [active, moduleMode, status]);

  // The page is usable as soon as the status call answers (or fails visibly).
  useEffect(() => {
    if (readyRef.current || (!status && !statusState.error)) return;
    readyRef.current = true;
    onReady?.();
  }, [onReady, status, statusState.error]);

  // A job advanced or finished: refresh the page and the focused record. Drafts live
  // apart from the record, so this never resets what the user is typing.
  useEffect(() => {
    if (!statusState.changeToken) return;
    setListToken((value) => value + 1);
    setDetailToken((value) => value + 1);
  }, [statusState.changeToken]);

  const refreshReview = useCallback(() => {
    setListToken((value) => value + 1);
    setDetailToken((value) => value + 1);
  }, []);

  useEffect(() => {
    if (!active || !reviewDesk) return;
    const controller = new AbortController();
    let previous: string | undefined;
    const check = async () => {
      try {
        const { revision } = await galleryApi.loraReviewRevision(controller.signal);
        if (controller.signal.aborted) return;
        if (previous !== undefined && revision !== previous) refreshReview();
        previous = revision;
      } catch {
        // Transient polling failures leave the current review visible.
      }
    };
    void check();
    const timer = window.setInterval(() => void check(), 3500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [active, reviewDesk, refreshReview]);

  useEffect(() => {
    if (!reviewDesk) setEditingReviewCaption(false);
  }, [reviewDesk]);

  const query = useMemo<AssetQuery>(() => {
    const value: AssetQuery = {};
    if (debouncedSearch) value.q = debouncedSearch;
    if (filters.rootId) value.rootId = filters.rootId;
    if (filters.collection !== undefined) value.collection = filters.collection;
    if (filters.minRating) value.minRating = filters.minRating;
    if (filters.hasMetadata !== undefined) value.hasMetadata = filters.hasMetadata;
    if (filters.needsReverse) value.needsReverse = true;
    if (reviewDesk && reviewFilter) value.review = reviewFilter;
    return value;
  }, [debouncedSearch, filters, reviewDesk, reviewFilter]);

  const backendReady = Boolean(status);
  const [knownTotal, setKnownTotal] = useState(0);
  const { grid, containerRef, scrollToIndex, scrollToTop } = useVirtualGrid({
    itemCount: knownTotal,
    minColumnWidth: prefs.tileSize,
    gap: GRID_GAP,
    aspectRatio: 1,
    paddingX: GRID_PADDING * 2,
    paddingTop: GRID_PADDING,
    overscanRows: 3
  });
  const data = useAssetWindow(
    query,
    { start: grid.startIndex, end: grid.endIndex },
    active && backendReady,
    listToken
  );
  const total = data.total ?? 0;
  useEffect(() => setKnownTotal(total), [total]);
  const pageError = data.error;

  // Synchronous mirrors: several key presses can arrive before React re-renders.
  const dataRef = useRef(data);
  dataRef.current = data;
  const focusRef = useRef(focus);
  focusRef.current = focus;
  const pendingFocusRef = useRef(pendingFocusIndex);
  pendingFocusRef.current = pendingFocusIndex;

  // New query: back to the top, nothing focused yet.
  useEffect(() => {
    scrollToTop();
    setFocus(null);
    setPendingFocusIndex(null);
    anchorIndexRef.current = null;
  }, [query, scrollToTop]);

  // Something always focused once the first item is in; keep the focused
  // index in step with refreshed data (inserts shift positions).
  useEffect(() => {
    if (pendingFocusIndex !== null) {
      const item = data.getItem(pendingFocusIndex);
      if (item) {
        setFocus({ id: item.id, index: pendingFocusIndex });
        setPendingFocusIndex(null);
      }
      return;
    }
    if (!focus) {
      const first = data.getItem(0);
      if (first) setFocus({ id: first.id, index: 0 });
      return;
    }
    const index = data.indexOf(focus.id);
    if (index >= 0 && index !== focus.index) setFocus({ id: focus.id, index });
  }, [data, focus, pendingFocusIndex]);

  const { asset, setAsset, error: detailError } = useAssetDetail(showReviewEvidence ? null : focusedId, detailToken);
  const promptOptions = useMemo(() => {
    const options = buildPromptOptions(mode, prefs.rules);
    if (mode === "train" && filters.rootId) options.rootId = filters.rootId;
    return options;
  }, [mode, prefs.rules, filters.rootId]);
  const { prompts, error: previewError } = usePromptPreview(asset, promptOptions);

  const draft = asset ? (drafts[asset.id] ?? draftFromAsset(asset)) : null;
  const dirty = Boolean(asset && draft && drafts[asset.id] && Object.keys(draftPatch(asset, draft)).length);

  const updateDraft = useCallback(
    (next: AssetDraft) => {
      if (!asset) return;
      setSaveError(null);
      setDrafts((current) => ({ ...current, [asset.id]: next }));
    },
    [asset]
  );

  const save = useCallback(async () => {
    if (!asset || !draft) return;
    const patch = draftPatch(asset, draft);
    if (!Object.keys(patch).length) return;
    const savedDraft = draft;
    const id = asset.id;
    setSaving(true);
    setSaveError(null);
    try {
      const updated = await galleryApi.editAsset(id, patch);
      if (savedDraft.aiRequestId) {
        await aiRequest(`/requests/${savedDraft.aiRequestId}/caption-decision`, {
          decision: "accepted"
        }).catch(() =>
          setSaveError(
            "Image edits saved; AI provenance update failed. Refresh the review ledger before retrying."
          )
        );
      }
      // Only adopt the response if the user is still on the same image.
      setAsset((current) => (current?.id === id ? updated : current));
      // Drop the draft only if nothing was typed while the save was in flight.
      setDrafts((current) => {
        if (current[id] !== savedDraft) return current;
        const next = { ...current };
        delete next[id];
        return next;
      });
      setListToken((value) => value + 1);
    } catch (err) {
      setSaveError(errorText(err));
    } finally {
      setSaving(false);
    }
  }, [asset, draft, setAsset]);

  const revert = useCallback(() => {
    if (!asset) return;
    setSaveError(null);
    setDrafts((current) => {
      const next = { ...current };
      delete next[asset.id];
      return next;
    });
  }, [asset]);

  const setRatingNow = useCallback(
    async (rating: number) => {
      if (!asset) return;
      const id = asset.id;
      try {
        const updated = await galleryApi.editAsset(id, { rating });
        setAsset((current) => (current?.id === id ? updated : current));
        setDrafts((current) => (current[id] ? { ...current, [id]: { ...current[id], rating } } : current));
        setListToken((value) => value + 1);
      } catch (err) {
        showToast(`Rating failed: ${errorText(err)}`, { variant: "error" });
      }
    },
    [asset, setAsset, showToast]
  );

  const step = useCallback(
    (delta: number) => {
      const count = dataRef.current.total ?? 0;
      if (!count) return;
      const from = pendingFocusRef.current ?? focusRef.current?.index ?? -1;
      const index = Math.max(0, Math.min(count - 1, from + delta));
      if (index === from) return;
      scrollToIndex(index);
      const item = dataRef.current.getItem(index);
      if (item) {
        focusRef.current = { id: item.id, index };
        pendingFocusRef.current = null;
        setFocus(focusRef.current);
        setPendingFocusIndex(null);
      } else {
        pendingFocusRef.current = index;
        setPendingFocusIndex(index);
      }
    },
    [scrollToIndex]
  );

  // Keyboard: ←/→ switch image, 0–5 rate (saved immediately), A select page.
  useEffect(() => {
    if (!active || dialog || viewerOpen) return;
    function onKey(event: KeyboardEvent) {
      if (event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) return;
      if (event.key === "ArrowRight") {
        event.preventDefault();
        step(1);
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        step(-1);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        step(grid.columns);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        step(-grid.columns);
      } else if (/^[0-5]$/.test(event.key)) {
        event.preventDefault();
        void setRatingNow(Number(event.key));
      } else if (
        event.key === "Enter" &&
        asset &&
        !(shouldObscure(asset.contentRating, prefs.revealAll) && !revealed.has(asset.id))
      ) {
        setViewerOpen(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, asset, dialog, grid.columns, prefs.revealAll, revealed, setRatingNow, step, viewerOpen]);

  // Tile callbacks stay stable (memoized tiles); they read the latest data via refs.
  const focusTile = useCallback((id: string, index: number) => {
    anchorIndexRef.current = index;
    setPendingFocusIndex(null);
    setFocus({ id, index });
  }, []);

  const toggleSelect = useCallback((id: string, index: number) => {
    anchorIndexRef.current = index;
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const rangeSelect = useCallback(
    (index: number) => {
      const from = anchorIndexRef.current ?? focusRef.current?.index ?? index;
      const [a, b] = from < index ? [from, index] : [index, from];
      let missing = 0;
      const ids: string[] = [];
      for (let i = a; i <= b; i += 1) {
        const id = dataRef.current.getItem(i)?.id;
        if (id) ids.push(id);
        else missing += 1;
      }
      setSelected((current) => new Set([...current, ...ids]));
      if (missing)
        showToast(
          `${missing} images in the range were not loaded yet and were skipped; scroll past them and select again`,
          { variant: "error" }
        );
    },
    [showToast]
  );

  const selectVisible = useCallback(() => {
    const ids: string[] = [];
    const first = grid.firstVisibleRow * grid.columns;
    const last = Math.min(total, (grid.lastVisibleRow + 1) * grid.columns);
    for (let i = first; i < last; i += 1) {
      const item = data.getItem(i);
      if (item) ids.push(item.id);
    }
    setSelected((current) => new Set([...current, ...ids]));
  }, [data, grid.columns, grid.firstVisibleRow, grid.lastVisibleRow, total]);

  async function selectCurrentLocation() {
    if (!selectionRootId || locationRequest.current) return;
    const controller = new AbortController();
    locationRequest.current = controller;
    setSelectingLocation(true);
    try {
      const { ids, missing } = await collectLocationSelection((offset, limit) =>
        galleryApi.assets({ rootId: selectionRootId, offset, limit }, controller.signal)
      );
      if (controller.signal.aborted || selectionRootRef.current !== selectionRootId) return;
      setSelected(new Set(ids));
      if (missing) showToast(`已选中 ${ids.length} 张，跳过 ${missing} 张离线图片。`);
      else if (!ids.length) showToast("当前图集没有可选图片。");
    } catch (error) {
      if (!controller.signal.aborted && selectionRootRef.current === selectionRootId) {
        showToast(errorText(error), { variant: "error" });
      }
    } finally {
      if (locationRequest.current === controller) {
        locationRequest.current = null;
        setSelectingLocation(false);
      }
    }
  }

  const selectedIds = useMemo(() => [...selected], [selected]);
  let selectedInView = 0;
  for (let i = grid.startIndex; i < grid.endIndex; i += 1) {
    const item = data.getItem(i);
    if (item && selected.has(item.id)) selectedInView += 1;
  }
  const offPage = selected.size - selectedInView;

  const capabilities = status?.capabilities;
  const wd = capabilities?.adapters?.wd_onnx ?? capabilities?.adapters?.wd;
  const wdReady = Boolean(wd?.ready);
  const pixaiReady = Boolean(capabilities?.adapters?.pixai_v10?.ready);
  const datasetReady = Boolean(capabilities?.adapters?.dataset_wd?.ready && pixaiReady);
  const manualModel = datasetReady ? "dataset" : pixaiReady ? "pixai_v10" : "wd";
  const manualTaggers = datasetReady ? "WD + PixAI v1.0" : pixaiReady ? "PixAI v1.0" : "WD";
  const wdBlockers = wd?.blockers?.length
    ? wd.blockers.join("; ")
    : "WD tagger not ready (model path, onnxruntime-gpu or CUDA not set up)";

  async function runJob(job: GalleryJob, action: "pause" | "resume" | "cancel") {
    try {
      await galleryApi.controlJob(job.id, action);
      statusState.refresh();
    } catch (err) {
      showToast(errorText(err), { variant: "error" });
    }
  }

  async function rescan(rootId?: string) {
    try {
      await galleryApi.scan(rootId);
      showToast(rootId ? "Scanning location" : "Scanning all locations");
      statusState.refresh();
    } catch (err) {
      showToast(errorText(err), { variant: "error" });
    }
  }

  async function processSelected() {
    try {
      await galleryApi.process(selectedIds, manualModel);
      showToast(`Queued ${manualTaggers} tagging for ${selectedIds.length} images`);
      statusState.refresh();
    } catch (err) {
      showToast(errorText(err), { variant: "error" });
    }
  }

  async function applyBatch(patch: { rating?: number; collection?: string; addTags?: string[] }) {
    let failed = 0;
    for (const id of selectedIds) {
      try {
        const body: Parameters<typeof galleryApi.editAsset>[1] = {};
        if (patch.rating !== undefined) body.rating = patch.rating;
        if (patch.collection !== undefined) body.collection = patch.collection.trim();
        if (patch.addTags) {
          const current = await galleryApi.asset(id);
          body.personalTags = parsePersonalTags([...current.personalTags, ...patch.addTags].join(","));
        }
        const updated = await galleryApi.editAsset(id, body);
        setAsset((current) => (current?.id === id ? updated : current));
      } catch {
        failed += 1;
      }
    }
    setListToken((value) => value + 1);
    statusState.refresh();
    showToast(
      failed
        ? `Updated ${selectedIds.length - failed} images, ${failed} failed`
        : `Updated ${selectedIds.length} images`,
      {
        variant: failed ? "error" : "info"
      }
    );
  }

  function copy(text: string, what: string) {
    void navigator.clipboard.writeText(text).then(
      () => showToast(`Copied ${what}`),
      () => showToast("Copy failed: clipboard unavailable", { variant: "error" })
    );
  }

  // ── Render ────────────────────────────────────────────────────────────────

  if (!status) {
    const error = statusState.error;
    const missingRoutes = error instanceof GalleryApiError && error.status === 404;
    return (
      <div className="gal-page gal-page--blocked">
        {error ? (
          <div className="ui-empty-state">
            <strong>{missingRoutes ? "Backend has no gallery API" : "Cannot reach the gallery API"}</strong>
            <span>
              {missingRoutes
                ? "The running backend is out of date (no /api/gallery). Restart the app"
                : errorText(error)}
            </span>
            <button type="button" onClick={statusState.refresh}>
              <IconRefresh size={14} /> Retry
            </button>
          </div>
        ) : (
          <div className="page-loading">Connecting to gallery…</div>
        )}
      </div>
    );
  }

  const scanning = status.jobs.some((job) => job.type === "scan" && isActiveJob(job));
  const filtering = Boolean(
    debouncedSearch ||
    filters.rootId ||
    filters.collection !== undefined ||
    filters.minRating ||
    filters.hasMetadata !== undefined ||
    filters.needsReverse || (reviewDesk && reviewFilter)
  );
  const emptyState = !status.roots.length ? (
    <div className="ui-empty-state">
      <span className="ui-empty-state__icon">
        <IconGallery size={20} />
      </span>
      <strong>Gallery is empty</strong>
      <span>Add a folder of images to start</span>
      <button type="button" className="ui-btn--solid" onClick={() => setDialog({ kind: "add-root" })}>
        <IconFolderPlus size={14} /> Add location
      </button>
    </div>
  ) : filtering ? (
    <div className="ui-empty-state">
      <strong>No matching images</strong>
      <button
        type="button"
        onClick={() => {
          setSearch("");
          setReviewFilter("");
          setFilters({
            rootId: undefined,
            collection: undefined,
            minRating: 0,
            hasMetadata: undefined,
            needsReverse: false
          });
        }}
      >
        Clear search and filters
      </button>
    </div>
  ) : scanning ? (
    <div className="ui-empty-state">
      <strong>Scanning…</strong>
    </div>
  ) : (
    <div className="ui-empty-state">
      <strong>No images found in these locations</strong>
      <span>Check the paths or rescan (PNG, JPG, WEBP)</span>
    </div>
  );

  const obscured = asset
    ? shouldObscure(asset.contentRating, prefs.revealAll) && !revealed.has(asset.id)
    : false;
  const trainingRoot = status.roots.find((root) => root.id === filters.rootId && root.source === "Blender training renders");
  const pageTitle = loraStage === "lora-labels" ? "标签" : loraStage === "lora-train" ? "LoRA 训练"
    : loraStage === "lora" ? "图集" : moduleMode === "train" ? "LoRA 训练图集" : "Gallery";

  return (
    <div className="gal-page">
      <header className="gal-bar">
        <h1 className="gal-bar__title">{pageTitle}</h1>
        {loraStage ? <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "lora-workspace" })}>
          {loraWorkspace ? `${loraWorkspace.document.name} · ${loraWorkspace.document.version}` : "NAS 工作区"}
        </button> : null}
        <span className="gal-bar__count">{status.total} images</span>
        <label className="gal-search">
          <IconSearch size={14} />
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search files, prompts, tags, models, notes"
            aria-label="Search gallery"
            onKeyDown={(event) => {
              if (event.key === "Escape") setSearch("");
            }}
          />
        </label>
        {!moduleMode ? <div className="ui-seg" role="radiogroup" aria-label="Mode">
          <button
            type="button"
            aria-pressed={prefs.mode === "prompt"}
            onClick={() => setPrefs({ ...prefs, mode: "prompt" })}
            title="Recreate the image: union of model tags, keep everything"
          >
            Prompt mode
          </button>
          <button
            type="button"
            aria-pressed={prefs.mode === "train"}
            onClick={() => setPrefs({ ...prefs, mode: "train" })}
            title="LoRA captions: intersection of model tags, drop traits bound to the trigger"
          >
            Training mode
          </button>
        </div> : null}
        {reviewDesk ? (
          <select aria-label="审核标记筛选" value={reviewFilter}
            onChange={(event) => setReviewFilter(event.target.value as typeof reviewFilter)}>
            <option value="">全部图像</option>
            <option value="flagged">全部待处理</option>
            <option value="fix-tags">{REVIEW_LABELS["fix-tags"]}</option>
            <option value="rerender">{REVIEW_LABELS.rerender}</option>
          </select>
        ) : null}
        {reviewDesk ? <button type="button" className="ui-btn--sm" onClick={() => setEditingReviewCaption((value) => !value)}>
          {editingReviewCaption ? "返回审核证据" : "编辑现有标注"}
        </button> : null}
        {!loraStage || reviewDesk ? (
          <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "rules" })}>
            <IconSliders size={14} /> {loraStage ? "标签规则" : "Rules"}
          </button>
        ) : null}
        {loraStage === "lora-labels" && trainingRoot ? (
          <button type="button" className="ui-btn--sm" onClick={() => void rescan(trainingRoot.id)}>
            <IconSparkle size={14} /> 双模型打标
          </button>
        ) : null}
        {loraStage === "lora" || (!loraStage && moduleMode !== "prompt") ? (
          <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "character-render" })}>
            角色渲染
          </button>
        ) : null}
        {loraStage === "lora" || (!loraStage && moduleMode === "train") ? (
          <button type="button" className="ui-btn--sm ui-btn--solid" onClick={() => setDialog({ kind: "character-dataset" })}>
            从角色文件夹生成训练集
          </button>
        ) : null}
        {loraStage === "lora" ? (
          <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "archive", operation: "restore" })}>
            恢复数据集
          </button>
        ) : null}
        {loraStage === "lora-train" ? (
          <button type="button" className="ui-btn--sm" disabled={!selectionRootId && !selected.size}
            onClick={() => setDialog({ kind: "training-preflight" })}>训练前检查</button>
        ) : null}
        {loraStage === "lora-train" ? (
          <button type="button" className="ui-btn--sm" disabled={!selectionRootId || selectingLocation}
            title={selectionRootId ? "包括当前搜索和筛选未显示的在线图片" : "先在左侧 Locations 选一个图集"}
            onClick={() => void selectCurrentLocation()}>
            {selectingLocation ? "正在全选…" : "全选当前图集"}
          </button>
        ) : null}
        {loraStage === "lora-train" ? (
          <button type="button" className="ui-btn--sm ui-btn--solid" disabled={dirty || saving}
            title={dirty ? "先保存标签编辑" : undefined}
            onClick={() => setDialog({ kind: "archive", operation: "seal" })}>
            封存数据集
          </button>
        ) : null}
        <span className="gal-bar__spacer" />
        <label className="gal-size" title="Thumbnail size">
          <input
            type="range"
            min={88}
            max={240}
            step={4}
            value={prefs.tileSize}
            onChange={(event) => setPrefs({ ...prefs, tileSize: Number(event.target.value) })}
            aria-label="Thumbnail size"
          />
        </label>
        <button
          type="button"
          className={`ui-btn--sm${prefs.revealAll ? " gal-bar__reveal-on" : ""}`}
          onClick={() => setPrefs({ ...prefs, revealAll: !prefs.revealAll })}
          title="Toggle blur for sensitive, questionable and explicit images"
          aria-pressed={prefs.revealAll}
        >
          {prefs.revealAll ? <IconEye size={14} /> : <IconEyeOff size={14} />}
          {prefs.revealAll ? "Showing all ratings" : "Blurring sensitive/adult"}
        </button>
      </header>

      <div className="gal-body">
        <GalleryNav
          roots={status.roots}
          collections={status.collections}
          jobs={status.jobs}
          filters={filters}
          onFiltersChange={setFilters}
          onAddRoot={() => setDialog({ kind: "add-root" })}
          onRescan={(rootId) => void rescan(rootId)}
          onAddCollection={() => setDialog({ kind: "new-collection" })}
          onJobAction={(job, action) => void runJob(job, action)}
          onMessage={(message) => showToast(message)}
        />

        <main className="gal-center">
          {selected.size ? (
            <div className="gal-selbar" role="toolbar" aria-label="Batch actions">
              <strong>{selected.size} selected</strong>
              {offPage > 0 ? <span className="gal-muted">({offPage} off screen)</span> : null}
              <button
                type="button"
                className="ui-btn--ghost ui-btn--sm"
                disabled={selectingLocation}
                onClick={() => setSelected(new Set())}
              >
                Clear selection
              </button>
              <span className="gal-bar__spacer" />
              {loraStage !== "lora-train" ? <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "batch" })}>
                Organize
              </button> : null}
              {loraStage !== "lora" ? <button
                type="button"
                className="ui-btn--sm"
                onClick={() => setDialog({ kind: "summary", ids: selectedIds, options: promptOptions })}
              >
                Summary
              </button> : null}
              {!loraStage || (loraStage === "lora-labels" && !trainingRoot) ? <button
                type="button"
                className="ui-btn--sm"
                onClick={() => void processSelected()}
                disabled={!wdReady && !pixaiReady}
                title={wdReady || pixaiReady ? undefined : wdBlockers}
              >
                <IconSparkle size={14} /> {manualTaggers}
              </button> : null}
              {!loraStage || loraStage === "lora-train" ? <button
                type="button"
                className="ui-btn--sm primary"
                disabled={selectingLocation}
                onClick={() => setDialog({ kind: "export", ids: selectedIds, options: promptOptions })}
              >
                <IconDownload size={14} /> {loraStage ? "导出训练集…" : "Export…"}
              </button> : null}
            </div>
          ) : (
            <div className="gal-selbar gal-selbar--idle">
              <span className="gal-muted">{pageError || data.total === null ? null : `${total} images`}</span>
              <span className="gal-bar__spacer" />
              {total ? (
                <button type="button" className="ui-btn--ghost ui-btn--sm" onClick={selectVisible}>
                  Select visible
                </button>
              ) : null}
            </div>
          )}

          {pageError ? (
            <div className="gal-page-load-error" role="alert">
              <strong>Some images could not load</strong>
              <span>{errorText(pageError)}</span>
              <button type="button" onClick={() => setListToken((value) => value + 1)}>
                <IconRefresh size={14} /> Retry
              </button>
            </div>
          ) : null}
          <GalleryGrid
            containerRef={containerRef}
            grid={grid}
            total={data.total}
            getItem={data.getItem}
            focusedId={focusedId}
            selected={selected}
            revealAll={prefs.revealAll}
            revealed={revealed}
            loading={data.loading}
            empty={emptyState}
            onFocus={focusTile}
            onToggleSelect={toggleSelect}
            onRangeSelect={rangeSelect}
          />
        </main>

        {showReviewEvidence && focusedId ? (
          <LoraReviewPanel key={focusedId} id={focusedId} rootId={filters.rootId}
            revision={detailToken} options={promptOptions} revealAll={prefs.revealAll} onChange={refreshReview} />
        ) : asset && draft ? (
          <GalleryDetail
            key={asset.id}
            asset={asset}
            prompts={prompts}
            promptError={previewError ? errorText(previewError) : null}
            draft={draft}
            dirty={dirty}
            saving={saving}
            saveError={saveError}
            mode={mode}
            collections={status.collections}
            obscured={obscured}
            onReveal={() => setRevealed((current) => new Set(current).add(asset.id))}
            onOpenImage={() => setViewerOpen(true)}
            onDraftChange={updateDraft}
            onSave={() => void save()}
            onRevert={revert}
            onCopy={copy}
            refreshKey={detailToken}
            onMessage={(message) => showToast(message)}
          />
        ) : (
          <aside className="gal-detail gal-detail--empty">
            {detailError ? (
              <div className="ui-empty-state">
                <strong>Could not load image details</strong>
                <span>{errorText(detailError)}</span>
              </div>
            ) : (
              <div className="ui-empty-state">{focusedId ? "Loading…" : "Select an image"}</div>
            )}
          </aside>
        )}
      </div>

      {dialog?.kind === "add-root" ? (
        <AddRootDialog
          onClose={() => setDialog(null)}
          onAdded={(message) => {
            showToast(message);
            statusState.refresh();
          }}
        />
      ) : null}
      {dialog?.kind === "new-collection" ? (
        <NewCollectionDialog
          onClose={() => setDialog(null)}
          onCreated={(name) => {
            showToast(`Created collection "${name}"`);
            statusState.refresh();
          }}
        />
      ) : null}
      {dialog?.kind === "character-dataset" ? (
        <CharacterDatasetDialog
          workspace={loraWorkspace}
          onClose={() => setDialog(null)}
          onAdded={(rootId, count) => {
            setFilters({ rootId, collection: undefined, minRating: 0, hasMetadata: undefined, needsReverse: false });
            setSearch("");
            showToast(`${count} 张训练图已导出，正在入库`);
            statusState.refresh();
          }}
        />
      ) : null}
      {dialog?.kind === "lora-workspace" ? (
        <LoraWorkspaceDialog selected={loraWorkspace}
          onUse={(workspace) => {
            setLoraWorkspace(workspace);
            window.localStorage.setItem("silverbench.loraWorkspace", workspace.folder);
            setDialog(null);
          }}
          onImport={(rootId) => {
            setFilters({ rootId, collection: undefined, minRating: 0, hasMetadata: undefined, needsReverse: false });
            setSearch("");
            statusState.refresh();
          }}
          onClose={() => setDialog(null)} />
      ) : null}
      {dialog?.kind === "character-render" ? (
        <CharacterRenderDialog
          onClose={() => setDialog(null)}
          onAdded={(rootId, count, review) => {
            setFilters({ rootId, collection: undefined, minRating: 0, hasMetadata: undefined, needsReverse: false });
            setSearch("");
            showToast(count === undefined
              ? (review ? `动作渲染完成，${review} 张待审` : "动作渲染完成，正在入库")
              : `${count} 张训练图正在入库${review ? `，${review} 张待审` : ""}`);
            if (count !== undefined) setDialog(null);
            statusState.refresh();
          }}
        />
      ) : null}
      {dialog?.kind === "rules" ? (
        <RulesDialog
          mode={mode}
          rules={prefs.rules}
          onChange={(rules) => setPrefs({ ...prefs, rules })}
          onClose={() => setDialog(null)}
        />
      ) : null}
      {dialog?.kind === "archive" ? (
        <DatasetArchiveDialog operation={dialog.operation} dataset={trainingRoot?.path}
          selected={selectedIds} options={promptOptions} onClose={() => setDialog(null)} />
      ) : null}
      {dialog?.kind === "batch" ? (
        <BatchEditDialog
          count={selected.size}
          collections={status.collections}
          onApply={applyBatch}
          onClose={() => setDialog(null)}
        />
      ) : null}
      {dialog?.kind === "summary" ? (
        <SummaryDialog
          ids={dialog.ids}
          options={dialog.options}
          onClose={() => setDialog(null)}
          onCopy={copy}
        />
      ) : null}
      {dialog?.kind === "export" ? (
        <ExportDialog
          ids={dialog.ids}
          mode={mode}
          options={dialog.options}
          split={trainingSplit}
          workspace={loraWorkspace}
          onClose={() => setDialog(null)}
        />
      ) : null}
      {dialog?.kind === "training-preflight" ? (
        <TrainingPreflightDialog ids={selectedIds} rootId={filters.rootId} options={promptOptions}
          split={trainingSplit} onSplitChange={setTrainingSplit} onClose={() => setDialog(null)} />
      ) : null}
      {viewerOpen && asset ? (
        <ImageViewer
          id={asset.id}
          filename={asset.filename}
          onClose={() => setViewerOpen(false)}
          onStep={step}
        />
      ) : null}
    </div>
  );
}
