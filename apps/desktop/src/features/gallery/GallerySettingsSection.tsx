import { useEffect, useState } from "react";
import { PathField } from "../../components/PathField";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import {
  CONTROL_KIND_LABELS,
  galleryApi,
  type ComfyServerCheck,
  type ComfyUiCheck,
  type ControlKind,
  type GalleryCapabilities,
  type GallerySettings,
  type TaggerThresholds
} from "./galleryApi";

const ALL_KINDS: ControlKind[] = ["pose", "depth", "lineart", "canny"];
const DEFAULT_KINDS: ControlKind[] = ["pose", "depth", "lineart"];
import { errorText } from "./useGallery";
import "./gallery.css";

type Fields = {
  wdModelPath: string;
  wdTagsPath: string;
  wdModelId: string;
  deviceId: string;
  wdProfileV3: boolean;
  pixaiModelPath: string;
  pixaiV10Directory: string;
  pixaiVersion: NonNullable<GallerySettings["pixaiVersion"]>;
  modelThresholds: TaggerThresholds;
  lowLoadTagging: boolean;
  taggingBatchSize: string;
  taggingCooldownSeconds: string;
  taggingMaxGpuTempC: string;
  pixaiUniqueGeneral: boolean;
  trainingRating: NonNullable<GallerySettings["trainingRating"]>;
  captionModelPath: string;
  comfyuiPath: string;
  autoReverse: boolean;
  comfyuiUrl: string;
  controlKinds: ControlKind[];
};

function fieldsFrom(settings: GallerySettings): Fields {
  return {
    wdModelPath: settings.wdModelPath ?? "",
    wdTagsPath: settings.wdTagsPath ?? "",
    wdModelId: settings.wdModelId ?? "",
    deviceId: settings.deviceId === undefined ? "" : String(settings.deviceId),
    wdProfileV3: settings.wdProfile === "wd-v3",
    pixaiModelPath: settings.pixaiModelPath ?? "",
    pixaiV10Directory: settings.pixaiV10Directory ?? "",
    pixaiVersion: settings.pixaiVersion ?? "v1.0",
    modelThresholds: settings.modelThresholds ?? {},
    lowLoadTagging: settings.taggingLowLoad?.enabled ?? false,
    taggingBatchSize: String(settings.taggingLowLoad?.batchSize ?? 8),
    taggingCooldownSeconds: String(settings.taggingLowLoad?.cooldownSeconds ?? 20),
    taggingMaxGpuTempC: String(settings.taggingLowLoad?.maxGpuTempC ?? 78),
    pixaiUniqueGeneral: settings.pixaiUniqueGeneral ?? true,
    trainingRating: settings.trainingRating ?? "all",
    captionModelPath: settings.captionModelPath ?? "",
    comfyuiPath: settings.comfyuiPath ?? "",
    autoReverse: settings.autoReverse !== false,
    comfyuiUrl: settings.comfyuiUrl ?? "",
    controlKinds: settings.controlKinds ?? DEFAULT_KINDS
  };
}

function AdapterState({ name, adapter }: { name: string; adapter: GalleryCapabilities["adapters"][string] }) {
  const state = adapter.runtimeVerified
    ? "Verified"
    : adapter.ready
      ? "Ready (unverified)"
      : adapter.implemented
        ? "Not ready"
        : "Not implemented";
  const tone = adapter.runtimeVerified
    ? "ok"
    : adapter.ready
      ? "info"
      : adapter.implemented
        ? "warn"
        : "muted";
  return (
    <div className="gset-adapter">
      <div className="gset-adapter__head">
        <strong>
          {adapter.modelId || name}
          {name === "dataset_wd" ? " · dataset runtime" : ""}
        </strong>
        <span className={`gal-src gal-src--${tone}`}>{state}</span>
      </div>
      {adapter.blockers?.length ? (
        <ul>
          {adapter.blockers.map((blocker, index) => (
            <li key={index}>{blocker}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

const PIXAI_V10_DEFAULTS = {
  general: 0.17,
  character: 0.27,
  style: 0.15,
  copyright: 0.24,
  meta: 0.17,
  rating: 0.41
};
const THRESHOLD_MODELS = [
  { id: "pixai-labs/pixai-tagger-v1.0", label: "PixAI v1.0", categories: Object.keys(PIXAI_V10_DEFAULTS) },
  { id: "pixai-labs/pixai-tagger-v0.9", label: "PixAI v0.9", categories: ["general", "character"] },
  {
    id: "SmilingWolf/wd-eva02-large-tagger-v3",
    label: "WD EVA02-Large v3",
    categories: ["general", "character", "artist", "copyright", "rating"]
  }
];

function ThresholdFields({
  values,
  onChange
}: {
  values: TaggerThresholds;
  onChange: (value: TaggerThresholds) => void;
}) {
  return (
    <details className="ui-field">
      <summary>Model thresholds by category</summary>
      {THRESHOLD_MODELS.map(({ id, label, categories }) => (
        <details key={id} className="ui-field">
          <summary>{label}</summary>
          {(["prompt", "train"] as const).map((mode) => (
            <fieldset key={mode} className="ui-field">
              <legend>{mode === "train" ? "Training" : "Prompt"}</legend>
              {categories.map((category) => {
                const recommended =
                  id === THRESHOLD_MODELS[0].id
                    ? PIXAI_V10_DEFAULTS[category as keyof typeof PIXAI_V10_DEFAULTS]
                    : category === "character"
                      ? mode === "train"
                        ? 0.85
                        : 0.75
                      : mode === "train"
                        ? 0.45
                        : 0.3;
                return (
                  <label className="ui-field" key={category}>
                    <span className="ui-field__label">{category}</span>
                    <input
                      type="number"
                      min={0}
                      max={1}
                      step=".01"
                      placeholder={String(recommended)}
                      value={values[id]?.[mode]?.[category] ?? ""}
                      onChange={(event) => {
                        const next = { ...values[id]?.[mode] };
                        const value = event.target.valueAsNumber;
                        if (Number.isFinite(value)) next[category] = value;
                        else delete next[category];
                        onChange({ ...values, [id]: { ...values[id], [mode]: next } });
                      }}
                    />
                  </label>
                );
              })}
            </fieldset>
          ))}
        </details>
      ))}
    </details>
  );
}

function ComfyUiStatus({ check }: { check: ComfyUiCheck | null }) {
  if (!check || !check.configured) return null;
  return check.ok ? (
    <span className="ui-field__hint gset-ok">
      ComfyUI found{check.portable ? " (portable)" : ""}: {check.inputDir}
    </span>
  ) : (
    <span className="ui-field__hint gset-bad">{check.error}</span>
  );
}

function ServerStatus({ check }: { check: ComfyServerCheck | null }) {
  if (!check) return null;
  if (!check.ok) return <span className="ui-field__hint gset-bad">{check.error}</span>;
  const available = ALL_KINDS.filter((kind) => check.preprocessors[kind]);
  return (
    <span className={`ui-field__hint ${check.warning ? "gset-warn" : "gset-ok"}`}>
      Connected to ComfyUI {check.version}; available:{" "}
      {available.map((kind) => `${CONTROL_KIND_LABELS[kind]} (${check.preprocessors[kind]})`).join(", ") ||
        "none"}
      {check.warning ? `. ${check.warning}` : ""}
    </span>
  );
}

export const GALLERY_SETTINGS_LABELS = {
  models: "Tagging models",
  tagging: "Tagging options",
  comfyui: "ComfyUI"
} as const;
export type GallerySettingsPage = keyof typeof GALLERY_SETTINGS_LABELS;

/** Share one draft across the settings pages that use the gallery API. */
export function GallerySettingsSection({ page }: { page: GallerySettingsPage | null }) {
  const [fields, setFields] = useState<Fields | null>(null);
  const [capabilities, setCapabilities] = useState<GalleryCapabilities | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [comfyCheck, setComfyCheck] = useState<ComfyUiCheck | null>(null);
  const comfyPath = useDebouncedValue(fields?.comfyuiPath ?? "", 300);
  const [serverCheck, setServerCheck] = useState<ComfyServerCheck | null>(null);
  const comfyUrl = useDebouncedValue(fields?.comfyuiUrl ?? "", 500);
  const comfyPageOpen = page === "comfyui" && fields !== null;

  useEffect(() => {
    if (!comfyPageOpen || !comfyUrl.trim()) {
      setServerCheck(null);
      return;
    }
    const controller = new AbortController();
    galleryApi
      .checkComfyServer(comfyUrl.trim(), controller.signal)
      .then(setServerCheck)
      .catch(() => {
        if (!controller.signal.aborted) setServerCheck(null);
      });
    return () => controller.abort();
  }, [comfyUrl, comfyPageOpen]);

  useEffect(() => {
    if (!comfyPageOpen) return;
    const controller = new AbortController();
    galleryApi
      .checkComfyUi(comfyPath, controller.signal)
      .then(setComfyCheck)
      .catch(() => {
        if (!controller.signal.aborted) setComfyCheck(null);
      });
    return () => controller.abort();
  }, [comfyPath, comfyPageOpen]);

  useEffect(() => {
    if (!page || fields) return;
    const controller = new AbortController();
    setError("");
    Promise.all([galleryApi.settings(controller.signal), galleryApi.capabilities(controller.signal)])
      .then(([nextSettings, nextCapabilities]) => {
        if (controller.signal.aborted) return;
        setFields(fieldsFrom(nextSettings));
        setCapabilities(nextCapabilities);
      })
      .catch((err) => {
        if (!(err instanceof DOMException && err.name === "AbortError")) setError(errorText(err));
      });
    return () => controller.abort();
  }, [fields, page]);

  async function save() {
    if (!fields) return;
    setSaving(true);
    setError("");
    setSaved(false);
    try {
      // Read-merge-write: the endpoint replaces the whole settings object.
      const current = await galleryApi.settings();
      const next: GallerySettings = { ...current };
      const assign = (key: keyof Fields, value: string) => {
        if (value.trim()) (next as Record<string, unknown>)[key] = value.trim();
        else delete (next as Record<string, unknown>)[key];
      };
      assign("wdModelPath", fields.wdModelPath);
      assign("wdTagsPath", fields.wdTagsPath);
      assign("wdModelId", fields.wdModelId);
      assign("pixaiModelPath", fields.pixaiModelPath);
      assign("pixaiV10Directory", fields.pixaiV10Directory);
      next.pixaiVersion = fields.pixaiVersion;
      next.pixaiUniqueGeneral = fields.pixaiUniqueGeneral;
      next.trainingRating = fields.trainingRating;
      next.modelThresholds = fields.modelThresholds;
      next.taggingLowLoad = {
        enabled: fields.lowLoadTagging,
        batchSize: Number(fields.taggingBatchSize),
        cooldownSeconds: Number(fields.taggingCooldownSeconds),
        maxGpuTempC: Number(fields.taggingMaxGpuTempC)
      };
      assign("captionModelPath", fields.captionModelPath);
      assign("comfyuiPath", fields.comfyuiPath);
      next.autoReverse = fields.autoReverse;
      assign("comfyuiUrl", fields.comfyuiUrl);
      next.controlKinds = fields.controlKinds;
      if (fields.deviceId.trim()) next.deviceId = Number(fields.deviceId);
      else delete next.deviceId;
      // Explicit only: the backend refuses to infer the model profile from a filename.
      if (fields.wdProfileV3) next.wdProfile = "wd-v3";
      else delete next.wdProfile;
      const result = await galleryApi.saveSettings(next);
      setFields(fieldsFrom(result));
      setCapabilities(await galleryApi.capabilities());
      setSaved(true);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSaving(false);
    }
  }

  const set = (patch: Partial<Fields>) => {
    setSaved(false);
    setFields((current) => (current ? { ...current, ...patch } : current));
  };

  if (!page) return null;

  return (
    <section className="settings-page">
      <div className="settings-page__head">
        <h3 className="settings-page__title">{GALLERY_SETTINGS_LABELS[page]}</h3>
        <div className="settings-page__actions">
          {saved ? (
            <span className="settings-muted" role="status">
              Saved
            </span>
          ) : null}
          <button
            type="button"
            className="ui-btn--sm ui-btn--solid"
            onClick={() => void save()}
            disabled={!fields || saving}
          >
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </div>
      {error ? (
        <div className="ui-error" role="alert">
          {error}
        </div>
      ) : null}
      {!fields ? (
        error ? null : (
          <p className="settings-muted">Loading…</p>
        )
      ) : (
        <>
          {page === "models" ? (
            <>
              <label className="ui-field">
                <span className="ui-field__label">PixAI version for tagging and captions</span>
                <select
                  value={fields.pixaiVersion}
                  onChange={(event) => set({ pixaiVersion: event.target.value === "v0.9" ? "v0.9" : "v1.0" })}
                >
                  <option value="v1.0">PixAI v1.0</option>
                  <option value="v0.9">PixAI v0.9</option>
                </select>
              </label>
              <section className="settings-group">
                <div className="settings-group__head">
                  <h4>WD Tagger</h4>
                </div>
                <div className="gset-fields">
                  <PathField
                    label="WD model (.onnx)"
                    kind="file"
                    filters={[{ name: "ONNX", extensions: ["onnx"] }]}
                    value={fields.wdModelPath}
                    onChange={(value) => set({ wdModelPath: value })}
                    placeholder="N:\Models\.taggers\wd-eva02-large-v3\model.onnx"
                  />
                  <PathField
                    label="WD tag list (selected_tags.csv)"
                    kind="file"
                    filters={[{ name: "CSV", extensions: ["csv"] }]}
                    value={fields.wdTagsPath}
                    onChange={(value) => set({ wdTagsPath: value })}
                  />
                  <label className="ui-field">
                    <span className="ui-field__label">WD model ID</span>
                    <input
                      value={fields.wdModelId}
                      placeholder="SmilingWolf/wd-eva02-large-tagger-v3"
                      onChange={(event) => set({ wdModelId: event.target.value })}
                      spellCheck={false}
                    />
                  </label>
                  <label className="gal-check">
                    <input
                      type="checkbox"
                      checked={fields.wdProfileV3}
                      onChange={(event) => set({ wdProfileV3: event.target.checked })}
                    />
                    WD v3 ONNX model and tag list (wd-v3 profile)
                  </label>
                </div>
              </section>
              <section className="settings-group">
                <div className="settings-group__head">
                  <h4>PixAI</h4>
                </div>
                <div className="gset-fields">
                  <PathField
                    label="PixAI v0.9 weights"
                    kind="file"
                    value={fields.pixaiModelPath}
                    onChange={(value) => set({ pixaiModelPath: value })}
                  />
                  <PathField
                    label="PixAI v1.0 model folder"
                    value={fields.pixaiV10Directory}
                    onChange={(value) => set({ pixaiV10Directory: value })}
                    hint="Defaults to pixai-tagger-v1.0 under the configured NAS tagger folder."
                  />
                </div>
              </section>
              <details className="settings-disclosure">
                <summary>Caption model</summary>
                <div className="gset-fields">
                  <PathField
                    label="Caption model weights"
                    kind="file"
                    value={fields.captionModelPath}
                    onChange={(value) => set({ captionModelPath: value })}
                  />
                </div>
              </details>
            </>
          ) : null}
          {page === "tagging" ? (
            <>
              <section className="settings-group">
                <div className="settings-group__head">
                  <h4>Tagging jobs</h4>
                </div>
                <div className="gset-fields">
                  <label className="ui-field">
                    <span className="ui-field__label">GPU index</span>
                    <input
                      type="number"
                      min={0}
                      value={fields.deviceId}
                      placeholder="0"
                      onChange={(event) => set({ deviceId: event.target.value })}
                    />
                  </label>
                  <label className="gal-check">
                    <input
                      type="checkbox"
                      checked={fields.autoReverse}
                      onChange={(event) => set({ autoReverse: event.target.checked })}
                    />
                    Queue images without metadata for reverse after each scan
                  </label>
                  <label className="gal-check">
                    <input
                      type="checkbox"
                      checked={fields.lowLoadTagging}
                      onChange={(event) => set({ lowLoadTagging: event.target.checked })}
                    />
                    低负载打标
                  </label>
                  {fields.lowLoadTagging ? (
                    <>
                      <div className="ui-field-row">
                        <label className="ui-field">
                          <span className="ui-field__label">每批图片数</span>
                          <input
                            type="number"
                            min={1}
                            max={200}
                            step={1}
                            value={fields.taggingBatchSize}
                            onChange={(event) => set({ taggingBatchSize: event.target.value })}
                          />
                        </label>
                        <label className="ui-field">
                          <span className="ui-field__label">批间冷却（秒）</span>
                          <input
                            type="number"
                            min={1}
                            max={600}
                            step={1}
                            value={fields.taggingCooldownSeconds}
                            onChange={(event) => set({ taggingCooldownSeconds: event.target.value })}
                          />
                        </label>
                        <label className="ui-field">
                          <span className="ui-field__label">暂停温度（°C）</span>
                          <input
                            type="number"
                            min={40}
                            max={95}
                            step={1}
                            value={fields.taggingMaxGpuTempC}
                            onChange={(event) => set({ taggingMaxGpuTempC: event.target.value })}
                          />
                        </label>
                      </div>
                      <span className="ui-field__hint">
                        读取本机 NVIDIA GPU
                        核心温度的最高值。达到阈值或读数不可用时暂停，冷却后可手动续跑。保存后对新任务和续跑生效。
                      </span>
                    </>
                  ) : null}
                </div>
              </section>
              <section className="settings-group">
                <div className="settings-group__head">
                  <h4>Training captions</h4>
                </div>
                <div className="gset-fields">
                  <label className="gal-check">
                    <input
                      type="checkbox"
                      checked={fields.pixaiUniqueGeneral}
                      onChange={(event) => set({ pixaiUniqueGeneral: event.target.checked })}
                    />
                    Include general tags unique to v1.0 in training at 0.50 or above
                  </label>
                  <label className="ui-field">
                    <span className="ui-field__label">Training export rating</span>
                    <select
                      value={fields.trainingRating}
                      onChange={(event) =>
                        set({ trainingRating: event.target.value === "safe" ? "safe" : "all" })
                      }
                    >
                      <option value="all">All ratings</option>
                      <option value="safe">Safe only</option>
                    </select>
                  </label>
                  <ThresholdFields
                    values={fields.modelThresholds}
                    onChange={(modelThresholds) => set({ modelThresholds })}
                  />
                </div>
              </section>
            </>
          ) : null}
          {page === "comfyui" ? (
            <div className="gset-fields">
              <PathField
                label="ComfyUI folder"
                value={fields.comfyuiPath}
                onChange={(value) => set({ comfyuiPath: value })}
                placeholder="D:\ComfyUI_windows_portable"
                status={<ComfyUiStatus check={comfyCheck} />}
              />
              <label className="ui-field">
                <span className="ui-field__label">ComfyUI URL</span>
                <input
                  value={fields.comfyuiUrl}
                  onChange={(event) => set({ comfyuiUrl: event.target.value })}
                  placeholder="http://127.0.0.1:8188"
                  spellCheck={false}
                />
                <ServerStatus check={serverCheck} />
              </label>
              <div className="ui-field">
                <span className="ui-field__label">Control maps for images without metadata</span>
                <div className="gset-kinds">
                  {ALL_KINDS.map((kind) => (
                    <label key={kind} className="gal-check">
                      <input
                        type="checkbox"
                        checked={fields.controlKinds.includes(kind)}
                        onChange={(event) =>
                          set({
                            controlKinds: event.target.checked
                              ? ALL_KINDS.filter(
                                  (item) => item === kind || fields.controlKinds.includes(item)
                                )
                              : fields.controlKinds.filter((item) => item !== kind)
                          })
                        }
                      />
                      {CONTROL_KIND_LABELS[kind]}
                    </label>
                  ))}
                </div>
              </div>
            </div>
          ) : null}
        </>
      )}
      {page === "models" && capabilities ? (
        <details className="settings-disclosure">
          <summary>Model status</summary>
          <div className="gset-caps">
            {Object.entries(capabilities.adapters ?? {})
              .filter(([name]) => name !== "pixai")
              .map(([name, adapter]) => (
                <AdapterState key={name} name={name} adapter={adapter} />
              ))}
            {capabilities.selectionBlockers?.length ? (
              <p className="settings-muted">
                Model selection not validated: {capabilities.selectionBlockers.join("; ")}
              </p>
            ) : null}
            {capabilities.unimplemented?.length ? (
              <p className="settings-muted">Not available yet: {capabilities.unimplemented.join(", ")}</p>
            ) : null}
          </div>
        </details>
      ) : null}
    </section>
  );
}
