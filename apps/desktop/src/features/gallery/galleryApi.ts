/** Gallery REST contract for Claude's frontend. No UI or workspace dependency. */
import { backendBaseUrl } from "../../lib/backendConfig";

export type JsonObject = Record<string, unknown>;
export type GalleryRoot = { id: string; path: string; source: string; recursive: boolean };
export type GalleryMetadata = {
  format: "a1111" | "comfyui" | "novelai" | "none";
  source: "metadata" | "none";
  positive: string;
  negative: string;
  parameters: JsonObject;
  model: string;
  loras: JsonObject[];
  warnings: string[];
  raw?: JsonObject;
};
export type TagCategory = "quality" | "rating" | "count" | "character" | "copyright" | "artist" | "general";
export type GalleryTag = {
  name: string;
  category: TagCategory;
  probability: number | null;
  source: string;
  selected: boolean;
  probabilities: Record<string, number>;
  categorySources: Record<string, string>;
  metadata: boolean;
};
export type PromptValue = { positive?: string; negative?: string };
export type GalleryUserEdits = {
  noobai?: PromptValue;
  anima?: PromptValue;
  positive?: string;
  negative?: string;
};
export type GalleryPrompt = {
  positive: string;
  negative: string;
  parameters: JsonObject;
  source: string;
  negativeSource: string;
  recommendations: JsonObject;
};
export type ModelTagResult = JsonObject & {
  tags: Array<{ name: string; category: TagCategory; probability: number }>;
};
export type GalleryPrompts = {
  noobai: GalleryPrompt;
  anima: GalleryPrompt;
  tags: GalleryTag[];
  warnings: string[];
  originalMetadata: GalleryMetadata;
  modelTags: Record<string, ModelTagResult>;
};
export type GalleryAsset = {
  id: string;
  path: string;
  filename: string;
  width: number;
  height: number;
  format: string;
  source: string;
  rating: number;
  personalTags: string[];
  notes: string;
  collection: string;
  missing: boolean;
  hasMetadata: boolean;
  contentRating: string | null;
  userEdits: GalleryUserEdits;
  modelTags: Record<string, ModelTagResult>;
  caption: string;
  createdAt: string;
  modifiedAt: string;
  metadata: GalleryMetadata;
};
export type GalleryAssetDetail = GalleryAsset & { prompts: GalleryPrompts };
/** List projection deliberately excludes prompts, notes, scores, edits and large graphs. */
export type GalleryAssetSummary = Omit<
  GalleryAsset,
  "metadata" | "notes" | "userEdits" | "modelTags" | "caption"
> & {
  metadata: Pick<GalleryMetadata, "format" | "source" | "model">;
  personalTagsCount: number;
};
export type GalleryJob = {
  id: string;
  type: "scan" | "wd" | "control" | "dataset-tags";
  rootIds: string[];
  status: "queued" | "running" | "paused" | "completed" | "cancelled" | "failed";
  processed: number;
  createdAt: string;
  modifiedAt: string;
  progress: {
    scanned: number;
    processed: number;
    imported: number;
    skipped: number;
    errors: string[];
    missing?: number;
    currentPath?: string;
    completedRoots?: string[];
    nextIndex?: number;
    total?: number;
    coolingDown?: boolean;
    gpuTemperatureC?: number;
    gpuTemperatureLimitC?: number;
    taggingPauseReason?: string;
  };
};
export type GalleryCapabilities = JsonObject & {
  localLibrary: boolean;
  originalMetadata: boolean;
  backgroundScanning: boolean;
  persistentJobs: boolean;
  fullTextSearch: boolean;
  exactDuplicateRelinking: boolean;
  watcher: boolean;
  semanticSearch: boolean;
  nearDuplicateSearch: boolean;
  artistReferences: boolean;
  dualComputerWorkers: boolean;
  gpuScheduling: boolean;
  comfyuiRoundtrip: boolean;
  available: boolean;
  runtimeVerified: boolean;
  networkTransfers: boolean;
  cpuFallback: boolean;
  adapters: Record<
    string,
    {
      implemented: boolean;
      ready: boolean;
      runtimeVerified: boolean;
      blockers: string[];
      modelId?: string;
      [key: string]: unknown;
    }
  >;
  selectionValidated: boolean;
  selectionBlockers: string[];
  unimplemented: string[];
};
export type TaggerThresholds = Record<string, Partial<Record<"prompt" | "train", Record<string, number>>>>;
export type GallerySettings = JsonObject & {
  wdModelPath?: string;
  wdTagsPath?: string;
  wdModelId?: string;
  wdProfile?: "wd-v3";
  wdModelSha256?: string;
  wdTagsSha256?: string;
  deviceId?: number;
  pixaiV10Directory?: string;
  modelThresholds?: TaggerThresholds;
  taggingLowLoad?: {
    enabled: boolean;
    batchSize: number;
    cooldownSeconds: number;
    maxGpuTempC: number;
  };
  pixaiUniqueGeneral?: boolean;
  trainingRating?: "all" | "safe";
  captionModelPath?: string;
  rules?: JsonObject;
  /** This computer's ComfyUI folder (portable bundle or the ComfyUI folder itself). */
  comfyuiPath?: string;
  /** Queue images without generation metadata for reverse inference after each scan (default on). */
  autoReverse?: boolean;
  /** ComfyUI server that runs the preprocessors: this computer or the other one on the LAN. */
  comfyuiUrl?: string;
  /** Control maps to make for images without metadata. */
  controlKinds?: ControlKind[];
};
export type ControlKind = "pose" | "depth" | "lineart" | "canny";
export const CONTROL_KIND_LABELS: Record<ControlKind, string> = {
  pose: "Pose",
  depth: "Depth",
  lineart: "Lineart",
  canny: "Canny"
};
export type ComfyServerCheck = {
  ok: boolean;
  url?: string;
  version?: string;
  error?: string;
  warning?: string;
  preprocessors: Partial<Record<ControlKind, string | null>>;
};
export type ControlMap = { kind: ControlKind; preprocessor: string; createdAt: string };
export type ComfyUiCheck = {
  ok: boolean;
  configured: boolean;
  error?: string;
  root?: string;
  portable?: boolean;
  inputDir?: string;
  outputDir?: string;
  modelsDir?: string;
};
export type ReferenceImage = { node: string; filename: string; found: boolean; path: string } | null;
export type GalleryBreakdown = {
  format: GalleryMetadata["format"];
  hasMetadata: boolean;
  comfyuiConfigured: boolean;
  workflowAvailable: boolean;
  nodeCount?: number;
  nodeTypes?: Record<string, number>;
  checkpoints?: Array<{ node: string; name: string; loader: string }>;
  vae?: Array<{ node: string; name: string }>;
  loras?: Array<{ node: string; name: string; strength_model?: number; strength_clip?: number }>;
  samplers?: Array<JsonObject & { node: string; type: string }>;
  controlnets?: Array<
    JsonObject & {
      node?: string;
      unit?: number;
      type?: string;
      model: string;
      preprocessor?: string;
      preprocessors?: string[];
      strength?: number;
      weight?: string;
      start_percent?: number;
      end_percent?: number;
      start?: string;
      end?: string;
      image: ReferenceImage;
    }
  >;
  ipadapters?: Array<
    JsonObject & { node: string; type: string; preprocessors: string[]; image: ReferenceImage }
  >;
  upscalers?: Array<{ node: string; name: string }>;
  inputImages?: Array<{ node: string; filename: string; found: boolean; path: string }>;
  adetailer?: Record<string, string>;
  hires?: Record<string, string>;
};
export type ReverseStatus = {
  pending: number;
  queued: number;
  auto: boolean;
  /** WD tagger stage. */
  ready: boolean;
  blockers: string[];
  tags: { pending: number; queued: number };
  controls: {
    enabled: boolean;
    url: string;
    kinds: ControlKind[];
    pending: number;
    queued: number;
    ready: boolean;
    error: string;
    preprocessors: Partial<Record<ControlKind, string | null>>;
  };
};
export type GalleryStatus = {
  total: number;
  roots: GalleryRoot[];
  collections: string[];
  jobs: GalleryJob[];
  capabilities: GalleryCapabilities;
};
export type PromptOptions = {
  mode?: "prompt" | "train";
  rootId?: string;
  trigger?: string;
  outfitTrigger?: string;
  removeTags?: string[];
  corrections?: Record<string, string>;
  generalThreshold?: number;
  characterThreshold?: number;
  captionStyle?: "mixed" | "tags" | "natural";
  trainingKind?: "character" | "style";
  sourceTag?: string;
};
export type AssetSort = "newest" | "oldest" | "rating";
export type AssetQuery = {
  q?: string;
  rootId?: string;
  collection?: string;
  minRating?: number;
  hasMetadata?: boolean;
  needsReverse?: boolean;
  review?: "flagged" | LoraReviewKind;
  online?: boolean;
  sort?: AssetSort;
  offset?: number;
  limit?: number;
};
export type LoraReviewKind = "fix-tags" | "rerender";
export type LoraReviewFlag = { kind: LoraReviewKind; reason: string; source: "desktop" | "mcp"; updatedAt: string };
export type LoraReviewEvidence = {
  id: string;
  filename: string;
  missing: boolean;
  contentRating: string | null;
  original: {
    caption: string;
    source: "render" | "metadata" | "none";
    tags: string[];
    action?: string | null;
    frame?: number | null;
    camera?: string | null;
    expression?: string | null;
    parts: Record<string, boolean>;
  };
  models: Array<{
    modelId: string; total: number; matched: number;
    scores: Array<{ name: string; category: string; probability: number | null; selected: boolean }>;
  }>;
  captions: { noobai: string; anima: string };
  trainingIssues?: { noobai: string[]; anima: string[] };
  flags: LoraReviewFlag[];
};
export type GalleryPageResult = {
  items: GalleryAssetSummary[];
  total: number;
  offset: number;
  limit: number;
};
export type GallerySummary = {
  count: number;
  tagFrequencies: Array<{ name: string; category: TagCategory; count: number; frequency: number }>;
  sharedTags: string[];
  sharedPrefix: { noobai: string; anima: string };
  warnings: string[];
};
export type GalleryExportRequest = PromptOptions & {
  ids: string[];
  destination: string;
  format: "noobai" | "anima";
  extension?: ".txt" | ".atxt";
  copyImages?: boolean;
  artifact?: "all" | "captions" | "json" | "csv" | "dataset";
  validationFraction?: number;
  splitSeed?: string;
  workspaceFolder?: string;
  workspaceRevision?: string;
  trainingModelId?: string;
};
export type TrainingSplitOptions = { validationFraction: number; splitSeed: string };
export type WorkspaceFormat = "noobai" | "anima";
export type TrainingModel = { id: string; name: string; format: WorkspaceFormat; path: string };
export type LoraFolders = Record<"models" | "renders" | "loras", string>;
export type LoraWorkspaceDocument = {
  name: string;
  version: string;
  profile: string;
  sampleActions: number | null;
  character: { blend: string; trigger: string; outfitTrigger: string };
  paths: Record<"renders" | "archives" | "datasets" | "loras", string>;
  renderRoot?: string;
  profiles: Record<string, { prepare: string; train: string }>;
};
export type LoraWorkspace = {
  folder: string; revision: string; document: LoraWorkspaceDocument;
  machine: { id: string | null; gpu: string };
  assignment: { prepare: string; train: string };
  trainingModels: TrainingModel[];
  resolved: { roleFolder: string; model: string; render: string; archive: string;
    datasets: Record<string, string>; loras: Record<string, string> };
  status: { rendered: boolean; exported: Record<string, boolean> };
};
export type TrainingPreflightResult = {
  total: number;
  ready: number;
  readyIds?: string[];
  selectionError?: string | null;
  findings: { id: string; filename: string; issues: string[] }[];
  models: Record<string, number>;
  modelFingerprints: Record<string, { modelSha256: string; tagsSha256: string }> | null;
  modelCheckError: string | null;
  anomalies: Record<string, number>;
  distributions: Record<string, Record<string, number>>;
  similarCount: number;
  similar: { first: string; second: string }[];
  hints: string[];
  split: Record<string, number>;
  splitError: string | null;
};
export type GalleryExportResult = { count: number; destination: string; files: string[]; warnings: string[]; handoff?: string };
export type GalleryAssetPatch = Partial<
  Pick<
    GalleryAsset,
    "rating" | "personalTags" | "notes" | "collection" | "userEdits" | "modelTags" | "caption"
  >
>;

/** Caller can distinguish an actionable HTTP error from fetch/abort failures. */
export class GalleryApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: unknown
  ) {
    super(
      typeof detail === "string" ? detail : `Gallery request failed (${status}): ${JSON.stringify(detail)}`
    );
    this.name = "GalleryApiError";
  }
}

export async function galleryRequest<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${backendBaseUrl()}/api/gallery${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal
  });
  const result: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = result && typeof result === "object" && "detail" in result ? result.detail : result;
    throw new GalleryApiError(response.status, detail ?? response.statusText);
  }
  return result as T;
}

const assetPath = (id: string) => `/assets/${encodeURIComponent(id)}`;
export function galleryImageUrl(id: string, full = false) {
  return `${backendBaseUrl()}/api/gallery${assetPath(id)}/${full ? "image" : "thumbnail"}`;
}
export function galleryControlUrl(id: string, kind: ControlKind, version = "") {
  return `${backendBaseUrl()}/api/gallery${assetPath(id)}/controls/${kind}${version ? `?v=${encodeURIComponent(version)}` : ""}`;
}
/** workflow.json download: drop it into ComfyUI to get the nodes back. */
export function galleryWorkflowUrl(id: string) {
  return `${backendBaseUrl()}/api/gallery${assetPath(id)}/workflow`;
}
/** A ControlNet / IPAdapter / img2img input image found in this computer's ComfyUI input folder. */
export function galleryReferenceUrl(id: string, node: string) {
  return `${backendBaseUrl()}/api/gallery${assetPath(id)}/reference/${encodeURIComponent(node)}`;
}

export function galleryRenderImageUrl(id: string, action: string, filename: string) {
  return `${backendBaseUrl()}/api/gallery/character-renders/${encodeURIComponent(id)}/${encodeURIComponent(action)}/${encodeURIComponent(filename)}`;
}

/** Thin typed calls only. State, selection, polling, drafts and layout belong to the frontend. */
export type AssetSelectionQuery = Omit<AssetQuery, "limit"> & {
  length?: number;
  firstId?: string;
  lastId?: string;
  skipOffline?: boolean;
};

function assetQueryParams(query: AssetQuery | AssetSelectionQuery) {
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined) params.set(key, String(value));
  });
  return params;
}

export const galleryApi = {
  status: (signal?: AbortSignal) => galleryRequest<GalleryStatus>("/status", undefined, signal),
  capabilities: (signal?: AbortSignal) =>
    galleryRequest<GalleryCapabilities>("/capabilities", undefined, signal),
  settings: (signal?: AbortSignal) => galleryRequest<GallerySettings>("/settings", undefined, signal),
  saveSettings: (settings: GallerySettings, signal?: AbortSignal) =>
    galleryRequest<GallerySettings>("/settings", settings, signal),
  addRoot: (root: Omit<GalleryRoot, "id">, signal?: AbortSignal) =>
    galleryRequest<GalleryRoot & { job: GalleryJob }>("/roots", root, signal),
  scan: (rootId?: string, signal?: AbortSignal) =>
    galleryRequest<GalleryJob>("/scan", rootId ? { rootId } : {}, signal),
  assets: (query: AssetQuery = {}, signal?: AbortSignal) =>
    galleryRequest<GalleryPageResult>(`/assets?${assetQueryParams(query)}`, undefined, signal),
  assetSelection: (query: AssetSelectionQuery, signal?: AbortSignal) =>
    galleryRequest<{ ids: string[]; missing: number }>(
      `/asset-selection?${assetQueryParams(query)}`, undefined, signal
    ),
  asset: (id: string, signal?: AbortSignal) =>
    galleryRequest<GalleryAssetDetail>(assetPath(id), undefined, signal),
  loraReviewEvidence: (id: string, payload: { rootId?: string; scoreQuery: string; options: PromptOptions }, signal?: AbortSignal) =>
    galleryRequest<LoraReviewEvidence>(`${assetPath(id)}/lora-review/evidence`, payload, signal),
  loraReviewRevision: (signal?: AbortSignal) =>
    galleryRequest<{ revision: string }>("/lora-review/revision", undefined, signal),
  flagLoraReview: (id: string, kind: LoraReviewKind, reason: string) =>
    galleryRequest<{ flags: LoraReviewFlag[] }>(`${assetPath(id)}/lora-review/flag`, { kind, reason }),
  resolveLoraReview: (id: string, flag: LoraReviewFlag) =>
    galleryRequest<{ flags: LoraReviewFlag[] }>(`${assetPath(id)}/lora-review/resolve`, { kind: flag.kind, updatedAt: flag.updatedAt }),
  editAsset: (id: string, patch: GalleryAssetPatch, signal?: AbortSignal) =>
    galleryRequest<GalleryAssetDetail>(assetPath(id), patch, signal),
  preview: (id: string, options: PromptOptions = {}, signal?: AbortSignal) =>
    galleryRequest<GalleryPrompts>(`${assetPath(id)}/preview`, options, signal),
  previewSelected: (ids: string[], options: PromptOptions = {}, signal?: AbortSignal) =>
    galleryRequest<{ items: GalleryAssetDetail[]; count: number }>("/preview", { ids, options }, signal),
  collections: (signal?: AbortSignal) =>
    galleryRequest<{ collections: string[] }>("/collections", undefined, signal),
  addCollection: (name: string, signal?: AbortSignal) =>
    galleryRequest<{ collections: string[] }>("/collections", { name }, signal),
  jobs: (signal?: AbortSignal) => galleryRequest<GalleryJob[]>("/jobs", undefined, signal),
  controlJob: (id: string, action: "pause" | "resume" | "cancel", signal?: AbortSignal) =>
    galleryRequest<GalleryJob>(`/jobs/${encodeURIComponent(id)}/${action}`, {}, signal),
  process: (ids: string[], model: "wd" | "dataset" | "pixai_v10" = "wd", signal?: AbortSignal) =>
    galleryRequest<GalleryJob>("/process", { ids, model }, signal),
  summary: (ids: string[], options: PromptOptions = {}, signal?: AbortSignal) =>
    galleryRequest<GallerySummary>("/summary", { ids, options }, signal),
  export: (request: GalleryExportRequest, signal?: AbortSignal) =>
    galleryRequest<GalleryExportResult>("/export", request, signal),
  trainingPreflight: (request: TrainingSplitOptions & { ids: string[]; rootId?: string; options: PromptOptions }, signal?: AbortSignal) =>
    galleryRequest<TrainingPreflightResult>("/training-preflight", request, signal),
  trainingModels: (signal?: AbortSignal) => galleryRequest<TrainingModel[]>("/lora-training-models", undefined, signal),
  addTrainingModel: (model: Omit<TrainingModel, "id">) => galleryRequest<TrainingModel>("/lora-training-models", model),
  loraFolders: (signal?: AbortSignal) => galleryRequest<LoraFolders>("/lora-folders", undefined, signal),
  saveLoraFolders: (values: LoraFolders) => galleryRequest<LoraFolders>("/lora-folders", values),
  workspaceFromModel: (blend: string) => galleryRequest<LoraWorkspace>("/lora-workspace/from-model", { blend }),
  openLoraWorkspace: (folder: string, signal?: AbortSignal) =>
    galleryRequest<LoraWorkspace>("/lora-workspace/open", { folder }, signal),
  useLoraWorkspace: (folder: string) =>
    galleryRequest<LoraWorkspace>("/lora-workspace/use", { folder }),
  saveLoraWorkspace: (folder: string, revision: string, changes: Pick<LoraWorkspaceDocument, "version" | "profile" | "sampleActions" | "character" | "paths" | "renderRoot"> & { assignment?: LoraWorkspace["assignment"] }) =>
    galleryRequest<LoraWorkspace>("/lora-workspace/save", { folder, revision, changes }),
  prepareLoraWorkspaceTraining: (folder: string, model: TrainingModel, revision: string) =>
    galleryRequest<{ datasetConfig: string; weightsDirectory: string; count: number; format: WorkspaceFormat; trainingModel: TrainingModel }>(
      "/lora-workspace/prepare-training", { folder, format: model.format, trainingModelId: model.id, revision }),
  breakdown: (id: string, signal?: AbortSignal) =>
    galleryRequest<GalleryBreakdown>(`${assetPath(id)}/breakdown`, undefined, signal),
  workflow: (id: string, signal?: AbortSignal) =>
    galleryRequest<JsonObject>(`${assetPath(id)}/workflow`, undefined, signal),
  checkComfyUi: (path?: string, signal?: AbortSignal) =>
    galleryRequest<ComfyUiCheck>(
      `/comfyui${path === undefined ? "" : `?${new URLSearchParams({ path })}`}`,
      undefined,
      signal
    ),
  reverseStatus: (signal?: AbortSignal) => galleryRequest<ReverseStatus>("/reverse", undefined, signal),
  queueReverse: (signal?: AbortSignal) =>
    galleryRequest<ReverseStatus & { jobs: GalleryJob[]; blocked: string[] }>("/reverse", {}, signal),
  checkComfyServer: (url?: string, signal?: AbortSignal) =>
    galleryRequest<ComfyServerCheck>(
      `/comfyui/server${url === undefined ? "" : `?${new URLSearchParams({ url })}`}`,
      undefined,
      signal
    ),
  queueControls: (ids: string[], kinds?: ControlKind[], signal?: AbortSignal) =>
    galleryRequest<GalleryJob>("/controls", { ids, kinds }, signal),
  controls: (id: string, signal?: AbortSignal) =>
    galleryRequest<ControlMap[]>(`${assetPath(id)}/controls`, undefined, signal),
  controlToComfyUi: (id: string, kind: ControlKind, signal?: AbortSignal) =>
    galleryRequest<{ name: string }>(`${assetPath(id)}/controls/${kind}/to-comfyui`, {}, signal)
};
