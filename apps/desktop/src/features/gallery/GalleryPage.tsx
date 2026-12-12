import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useToast } from "../../components/useToast";
import { aiRequest } from "../ai-review/aiApi";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import type { LoraTab } from "../../types/tools";
import {
  IconClose,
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
  type AssetSort,
  type AssetSelectionQuery,
  type GalleryJob,
  type PromptOptions,
  type TrainingSplitOptions,
  type TrainingModel,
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
import { GalleryDetail, type DetailSection } from "./GalleryDetail";
import { LoraReviewPanel, REVIEW_LABELS, type ReviewSection } from "./LoraReviewPanel";
import { TrainingPreflightDialog } from "./TrainingPreflightDialog";
import { LoraWorkspaceDialog } from "./LoraWorkspaceDialog";
import { LoraFoldersDialog } from "./LoraFoldersDialog";
import { TrainingModelDialog } from "./TrainingModelDialog";
import { GRID_GAP, GRID_PADDING, GalleryGrid } from "./GalleryGrid";
import { GalleryNav, type GalleryFilters } from "./GalleryNav";
import {
  DEFAULT_RULES,
  buildPromptOptions,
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
const DEFAULT_FILTERS: GalleryFilters = { rootId: undefined, collection: undefined, minRating: 0,
  hasMetadata: undefined, needsReverse: false };

type SelectionScope = "range" | "results" | "location";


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
  | { kind: "lora-folders" }
  | { kind: "training-model" }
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
  const [reviewSection, setReviewSection] = useState<ReviewSection>("flags");
  const [detailSection, setDetailSection] = useState<DetailSection>("organize");
  const [detailFormat, setDetailFormat] = useState<"noobai" | "anima">("noobai");
  const [previewCollapsed, setPreviewCollapsed] = useState(false);
  const [trainingSplit, setTrainingSplit] = useState<TrainingSplitOptions>({ validationFraction: 0, splitSeed: "silverbench" });
  const [loraWorkspace, setLoraWorkspace] = useState<LoraWorkspace>();
  const [models, setModels] = useState<TrainingModel[]>([]);
  const [modelId, setModelId] = useState(() => {
    try { return window.localStorage.getItem("silverbench.trainingModel") ?? "anima"; }
    catch { return "anima"; }
  });
  const [modelRevision, setModelRevision] = useState(0);
  const trainingModel = models.find((model) => model.id === modelId) ?? models[0];

  function selectTrainingModel(model: TrainingModel) {
    setModelId(model.id);
    setDetailFormat(model.format);
    try { window.localStorage.setItem("silverbench.trainingModel", model.id); }
    catch { showToast("本次已选用，无法在本机记住选择。"); }
  }

  useEffect(() => {
    if (!active || loraStage !== "lora-train") return;
    const controller = new AbortController();
    const folder = loraWorkspace?.folder;
    const load = folder
      ? galleryApi.openLoraWorkspace(folder, controller.signal).then((current) => {
          if (!controller.signal.aborted) setLoraWorkspace(current);
          return current.trainingModels;
        })
      : galleryApi.trainingModels(controller.signal);
    load.then((result) => {
      if (!controller.signal.aborted) setModels(result);
    }).catch((error) => {
      if (!controller.signal.aborted) showToast(errorText(error), { variant: "error" });
    });
    return () => controller.abort();
  }, [active, loraStage, modelRevision, loraWorkspace?.folder, showToast]);

  useEffect(() => {
    if (loraStage === "lora-train" && trainingModel) setDetailFormat(trainingModel.format);
  }, [loraStage, trainingModel]);
  const showReviewEvidence = reviewDesk && !editingReviewCaption;
  const initialTrainingRoot = useRef(false);
  const statusState = useGalleryStatus(active);
  const { status } = statusState;

  useEffect(() => {
    if (!active || !loraStage || loraWorkspace) return;
    let folder: string | null;
    try { folder = window.localStorage.getItem("silverbench.loraWorkspace"); }
    catch { return; }
    if (!folder) return;
    const controller = new AbortController();
    galleryApi.openLoraWorkspace(folder, controller.signal).then((workspace) => {
      if (!controller.signal.aborted) setLoraWorkspace(workspace);
    }).catch((error) => {
      if (!controller.signal.aborted) showToast(`LoRA 工作区未恢复 · ${errorText(error)}`, { variant: "error" });
    });
    return () => controller.abort();
  }, [active, loraStage, loraWorkspace, showToast]);

  const [search, setSearch] = useState("");
  const searchRef = useRef<HTMLInputElement | null>(null);
  const [sort, setSort] = useState<AssetSort>("newest");
  const debouncedSearch = useDebouncedValue(search.trim(), 300);
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const [listToken, setListToken] = useState(0);
  const [detailToken, setDetailToken] = useState(0);
  const [focus, setFocus] = useState<{ id: string; index: number } | null>(null);
  const focusedId = focus?.id ?? null;
  /** Keyboard moved onto a position whose chunk is still loading. */
  const [pendingFocusIndex, setPendingFocusIndex] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [selecting, setSelecting] = useState<SelectionScope | null>(null);
  const selectionRequest = useRef<{ controller: AbortController; scope: SelectionScope } | null>(null);
  const selectionRootId = active && loraStage === "lora-train" ? filters.rootId : undefined;
  const selectionRootRef = useRef(selectionRootId);
  selectionRootRef.current = selectionRootId;
  const anchorRef = useRef<{ id: string; index: number } | null>(null);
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

  const cancelSelection = useCallback(() => {
    selectionRequest.current?.controller.abort();
    selectionRequest.current = null;
    setSelecting(null);
  }, []);

  useEffect(() => () => selectionRequest.current?.controller.abort(), []);
  useEffect(() => {
    if (!active || selectionRequest.current?.scope === "location") cancelSelection();
  }, [active, cancelSelection, selectionRootId]);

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
    let timer: number | undefined;
    const check = async () => {
      try {
        const { revision } = await galleryApi.loraReviewRevision(controller.signal);
        if (controller.signal.aborted) return;
        if (previous !== undefined && revision !== previous) refreshReview();
        previous = revision;
      } catch {
        // Transient polling failures leave the current review visible.
      }
      if (!controller.signal.aborted) timer = window.setTimeout(check, 3500);
    };
    void check();
    return () => { controller.abort(); window.clearTimeout(timer); };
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
    if (filters.online !== undefined) value.online = filters.online;
    if (sort !== "newest") value.sort = sort;
    if (reviewDesk && reviewFilter) value.review = reviewFilter;
    return value;
  }, [debouncedSearch, filters, reviewDesk, reviewFilter, sort]);
  const queryRef = useRef(query);
  queryRef.current = query;
  useEffect(() => {
    if (selectionRequest.current?.scope !== "location") cancelSelection();
  }, [cancelSelection, query]);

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
    anchorRef.current = null;
    setViewerOpen(false);
  }, [query, scrollToTop]);

  // Something always focused once the first item is in; keep the focused
  // index in step with refreshed data (inserts shift positions).
  useEffect(() => {
    if (pendingFocusIndex !== null) {
      const item = data.getItem(pendingFocusIndex);
      if (data.total !== null && pendingFocusIndex >= data.total) {
        setPendingFocusIndex(null);
      } else if (item) {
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
    if (index >= 0 && index !== focus.index) {
      setFocus({ id: focus.id, index });
    } else if (index < 0 && !data.loading && !data.error && data.total !== null) {
      const fallbackIndex = Math.min(focus.index, data.total - 1);
      const fallback = data.getItem(fallbackIndex);
      if (fallback) setFocus({ id: fallback.id, index: fallbackIndex });
      else if (data.total === 0) setFocus(null);
    }
  }, [data, focus, pendingFocusIndex]);

  const { asset, setAsset, error: detailError } = useAssetDetail(showReviewEvidence ? null : focusedId, detailToken);
  const promptOptions = useMemo(() => {
    const options = buildPromptOptions(mode, prefs.rules);
    if (mode === "train" && filters.rootId) options.rootId = filters.rootId;
    return options;
  }, [mode, prefs.rules, filters.rootId]);
  const { prompts, error: previewError } = usePromptPreview(active && detailSection === "prompts" ? asset : null, promptOptions);

  const focusedItem = focus && data.getItem(focus.index);
  const viewerItem = pendingFocusIndex === null
    ? (focusedItem?.id === focusedId ? focusedItem : asset)
    : null;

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

  useEffect(() => {
    if (!active || !asset || dialog || viewerOpen) return;
    function saveShortcut(event: KeyboardEvent) {
      if (event.isComposing || event.defaultPrevented || event.repeat || event.altKey || event.shiftKey ||
        !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "s" ||
        document.querySelector('dialog[open], [aria-modal="true"]')) return;
      event.preventDefault();
      if (dirty && !saving) void save();
    }
    window.addEventListener("keydown", saveShortcut);
    return () => window.removeEventListener("keydown", saveShortcut);
  }, [active, asset, dialog, viewerOpen, dirty, saving, save]);

  // Keyboard navigation and shortcuts stay disabled while a dialog is open.
  useEffect(() => {
    if (!active || dialog || viewerOpen) return;
    function onKey(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey ||
          event.altKey || isTypingTarget(event.target)) return;
      if (event.key === "/" && searchRef.current) {
        event.preventDefault();
        searchRef.current.focus();
        searchRef.current.select();
        return;
      }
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
        if (viewerItem?.id === asset?.id) void setRatingNow(Number(event.key));
      } else if (
        event.key === "Enter" &&
        viewerItem &&
        (!(event.target instanceof HTMLElement) || event.target.tagName !== "BUTTON" ||
          event.target.classList.contains("gal-tile")) &&
        !(shouldObscure(viewerItem.contentRating, prefs.revealAll) && !revealed.has(viewerItem.id))
      ) {
        event.preventDefault();
        setViewerOpen(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, asset?.id, dialog, grid.columns, prefs.revealAll, revealed, setRatingNow, step, viewerItem, viewerOpen]);

  // Tile callbacks stay stable (memoized tiles); they read the latest data via refs.
  const focusTile = useCallback((id: string, index: number, preview = false) => {
    anchorRef.current = { id, index };
    setPendingFocusIndex(null);
    setFocus({ id, index });
    if (preview) setViewerOpen(true);
  }, []);

  const toggleSelect = useCallback((id: string, index: number) => {
    anchorRef.current = { id, index };
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const loadSelection = useCallback(async (scope: SelectionScope, requestQuery: AssetSelectionQuery) => {
    if (selectionRequest.current) return;
    const controller = new AbortController();
    const sourceQuery = queryRef.current;
    selectionRequest.current = { controller, scope };
    setSelecting(scope);
    function isCurrent() {
      return !controller.signal.aborted &&
        (scope === "location" ? selectionRootRef.current === requestQuery.rootId : queryRef.current === sourceQuery);
    }

    try {
      const { ids, missing } = await galleryApi.assetSelection(requestQuery, controller.signal);
      if (!isCurrent()) return;
      if (scope === "range") setSelected((current) => new Set([...current, ...ids]));
      else setSelected(new Set(ids));
      if (scope === "location") {
        if (missing) showToast(`已选中 ${ids.length} 张，跳过 ${missing} 张离线图片。`);
        else if (!ids.length) showToast("当前图集没有可选图片。");
      } else if (missing) {
        showToast(`Selected ${ids.length} online images and skipped ${missing} offline images.`);
      } else if (!ids.length) {
        showToast("No matching images to select.");
      }
    } catch (error) {
      if (isCurrent()) showToast(errorText(error), { variant: "error" });
    } finally {
      if (selectionRequest.current?.controller === controller) {
        selectionRequest.current = null;
        setSelecting(null);
      }
    }
  }, [showToast]);

  const rangeSelect = useCallback((id: string, index: number) => {
    const target = { id, index };
    const anchor = anchorRef.current ?? focusRef.current ?? target;
    const anchorIndex = dataRef.current.indexOf(anchor.id);
    if (anchorIndex < 0 && anchor.id !== id) {
      showToast("The gallery order changed. Click the first image and select the range again.", { variant: "error" });
      return;
    }
    const from = { id: anchor.id, index: anchorIndex < 0 ? index : anchorIndex };
    const [first, last] = from.index <= index ? [from, target] : [target, from];
    void loadSelection("range", {
      ...queryRef.current, offset: first.index, length: last.index - first.index + 1,
      firstId: first.id, lastId: last.id
    });
  }, [loadSelection, showToast]);

  const firstVisible = grid.firstVisibleRow * grid.columns;
  const endVisible = Math.min(total, (grid.lastVisibleRow + 1) * grid.columns);
  const selectVisible = useCallback(() => {
    const ids: string[] = [];
    for (let i = firstVisible; i < endVisible; i += 1) {
      const item = data.getItem(i);
      if (item) ids.push(item.id);
    }
    setSelected((current) => new Set([...current, ...ids]));
  }, [data, firstVisible, endVisible]);

  const selectedIds = useMemo(() => [...selected], [selected]);
  let selectedInView = 0;
  for (let i = firstVisible; i < endVisible; i += 1) {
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
    filters.needsReverse || filters.online !== undefined || (reviewDesk && reviewFilter)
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
          setFilters(DEFAULT_FILTERS);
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
  const preview = {
    rootId: filters.rootId,
    collapsed: previewCollapsed,
    onCollapse: () => setPreviewCollapsed((value) => !value),
    onOpenImage: () => setViewerOpen(true),
    onReveal: () => { if (focusedId) setRevealed((current) => new Set(current).add(focusedId)); },
    onCopy: copy
  };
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
        {loraStage ? (
          <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "lora-folders" })}>
            <IconSliders size={14} /> LoRA 设置
          </button>
        ) : null}
        <span className="gal-bar__count">{status.total} images</span>
        <div className="gal-search">
          <IconSearch size={14} />
          <input
            ref={searchRef}
            value={search}
            maxLength={1000}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="搜索文件、标签或提示词"
            aria-label="Search gallery"
            aria-keyshortcuts="/"
            title="Search gallery (/)"
            onKeyDown={(event) => {
              if (event.key === "Escape" && !event.nativeEvent.isComposing) setSearch("");
            }}
          />
          {search ? <button type="button" className="ui-btn--ghost ui-btn--icon ui-btn--sm"
            aria-label="Clear search" onClick={() => { setSearch(""); searchRef.current?.focus(); }}>
            <IconClose size={14} />
          </button> : null}
        </div>
        <select aria-label="Image order" title="Image order" value={sort}
          onChange={(event) => setSort(event.target.value as AssetSort)}>
          <option value="newest">Newest first</option>
          <option value="oldest">Oldest first</option>
          <option value="rating">Highest rated</option>
        </select>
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
        {reviewDesk ? <button type="button" className="ui-btn--sm" onClick={() => {
          if (!editingReviewCaption) setDetailSection("prompts");
          setEditingReviewCaption((value) => !value);
        }}>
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
        {loraStage === "lora-train" ? <>
          <label className="gal-training-model">
            训练模型
            <select value={trainingModel?.id ?? ""} aria-label="训练模型" title={trainingModel?.path || trainingModel?.name}
              onChange={(event) => {
                const picked = models.find((model) => model.id === event.target.value);
                if (picked) selectTrainingModel(picked);
              }}>
              {models.map((model) => <option key={model.id} value={model.id}>{model.name}</option>)}
            </select>
          </label>
          <button type="button" className="ui-btn--sm" onClick={() => setDialog({ kind: "training-model" })}>
            添加训练模型
          </button>
        </> : null}
        {loraStage === "lora-train" ? (
          <button type="button" className="ui-btn--sm" disabled={Boolean(selecting) || (!selectionRootId && !selected.size)}
            onClick={() => setDialog({ kind: "training-preflight" })}>训练前检查</button>
        ) : null}
        {loraStage === "lora-train" ? (
          <button type="button" className="ui-btn--sm" disabled={!selectionRootId || selecting !== null}
            title={selectionRootId ? "包括当前搜索和筛选未显示的在线图片" : "先在左侧 Locations 选一个图集"}
            onClick={() => void loadSelection("location", { rootId: selectionRootId, skipOffline: true })}>
            {selecting === "location" ? "正在全选…" : "全选当前图集"}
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
          className={`ui-btn--sm gal-bar__reveal${prefs.revealAll ? " gal-bar__reveal-on" : ""}`}
          aria-label={prefs.revealAll ? "Showing all ratings" : "Blurring sensitive/adult"}
          onClick={() => setPrefs({ ...prefs, revealAll: !prefs.revealAll })}
          title="Toggle blur for sensitive, questionable and explicit images"
          aria-pressed={prefs.revealAll}
        >
          {prefs.revealAll ? <IconEye size={14} /> : <IconEyeOff size={14} />}
          <span>{prefs.revealAll ? "Showing all ratings" : "Blurring sensitive/adult"}</span>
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
          {selecting ? (
            <div className="gal-selbar" role="status">
              <span>Selecting images…</span>
              <button type="button" className="ui-btn--ghost ui-btn--sm" onClick={cancelSelection}>Cancel</button>
            </div>
          ) : selected.size ? (
            <div className="gal-selbar" role="toolbar" aria-label="Batch actions">
              <strong>{selected.size} selected</strong>
              {offPage > 0 ? <span className="gal-muted">({offPage} off screen)</span> : null}
              <button
                type="button"
                className="ui-btn--ghost ui-btn--sm"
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
                disabled={loraStage === "lora-train" && (!trainingModel || Boolean(loraWorkspace && !loraWorkspace.resolved.datasets[trainingModel.id]))}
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
                <>
                  <button type="button" className="ui-btn--ghost ui-btn--sm" onClick={selectVisible}>
                    Select visible
                  </button>
                  <button type="button" className="ui-btn--ghost ui-btn--sm"
                    disabled={search.trim() !== debouncedSearch || Boolean(pageError)}
                    onClick={() => void loadSelection("results", query)}>
                    Select all results
                  </button>
                </>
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
            rootId={filters.rootId}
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
            preview={preview} item={viewerItem} section={reviewSection} onSection={setReviewSection}
            revision={detailToken} options={promptOptions} revealAll={prefs.revealAll || revealed.has(focusedId)} onChange={refreshReview} />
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
            preview={preview}
            section={detailSection}
            onSection={setDetailSection}
            format={detailFormat}
            onFormat={setDetailFormat}
            onDraftChange={updateDraft}
            onSave={() => void save()}
            onRevert={revert}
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
          key={loraWorkspace?.revision ?? "local"}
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
      {dialog?.kind === "training-model" ? (
        <TrainingModelDialog onClose={() => setDialog(null)} onAdded={(model) => {
          setModels((previous) => [...previous.filter((item) => item.id !== model.id), model]);
          selectTrainingModel(model);
          setModelRevision((revision) => revision + 1);
          setDialog(null);
        }} />
      ) : null}
      {dialog?.kind === "lora-folders" ? (
        <LoraFoldersDialog onClose={() => setDialog(null)} onSaved={() => {
          setModelRevision((revision) => revision + 1);
          showToast("LoRA 目录已保存");
          setDialog(null);
        }} />
      ) : null}
      {dialog?.kind === "lora-workspace" ? (
        <LoraWorkspaceDialog selected={loraWorkspace}
          onUse={(workspace) => {
            setLoraWorkspace(workspace);
            setModels(workspace.trainingModels);
            try { window.localStorage.setItem("silverbench.loraWorkspace", workspace.folder); }
            catch { showToast("工作区已打开，本机无法保存最近使用的路径。"); }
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
          trainingModel={loraStage === "lora-train" ? trainingModel : undefined}
          workspace={loraWorkspace}
          onClose={() => setDialog(null)}
        />
      ) : null}
      {dialog?.kind === "training-preflight" ? (
        <TrainingPreflightDialog ids={selectedIds} rootId={filters.rootId} options={promptOptions}
          split={trainingSplit} onSplitChange={setTrainingSplit} onClose={() => setDialog(null)}
          onSelect={(ids) => {
            setSelected(new Set(ids));
            setDialog(null);
            showToast(`已根据检查结果选中 ${ids.length} 张图片`);
          }} />
      ) : null}
      {active && viewerOpen ? (
        <ImageViewer
          rootId={filters.rootId}
          asset={viewerItem}
          obscured={Boolean(viewerItem &&
            shouldObscure(viewerItem.contentRating, prefs.revealAll) && !revealed.has(viewerItem.id))}
          loadError={pendingFocusIndex !== null && pageError ? errorText(pageError) :
            !viewerItem && detailError ? errorText(detailError) : ""}
          index={pendingFocusIndex ?? focus?.index ?? 0}
          total={total}
          onReveal={() => {
            if (viewerItem) setRevealed((current) => new Set(current).add(viewerItem.id));
          }}
          onClose={() => setViewerOpen(false)}
          onStep={step}
        />
      ) : null}
    </div>
  );
}
