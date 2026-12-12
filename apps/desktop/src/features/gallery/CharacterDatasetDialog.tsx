import { useCallback, useEffect, useRef, useState } from "react";
import { PathField } from "../../components/PathField";
import { usePollingJob } from "../../hooks/usePollingJob";
import { Dialog } from "./GalleryDialogs";
import { galleryRequest, type LoraWorkspace } from "./galleryApi";
import { errorText } from "./useGallery";

type PartTraining = "toggle" | "on" | "off";
type PartTags = Partial<Record<"tags_on" | "tags_off", string[]>>;

type Setup = {
  rig: string;
  head: string;
  detail: string;
  left: string;
  right: string;
  mask: string;
  faceMesh: string;
  eyes: string;
  landmarks: string;
  trigger: string;
  outfitTrigger?: string;
  partTraining?: Record<string, PartTraining>;
  partTags?: Record<string, PartTags>;
  toon: boolean;
};

type Rig = {
  name: string;
  bones: string[];
  meshes: string[];
  actions: number;
  overlays: number;
  suggested: Omit<Setup, "trigger" | "toon">;
  aegisforge?: {
    parts: Array<PartTags & { id: string; name_zh?: string; default: "shown" | "hidden"; train: PartTraining;
      meshes: string[]; group?: string }>;
    hidden_meshes: string[];
  };
};

type Inspection = {
  files: string[];
  model?: string;
  rigs?: Rig[];
  setup?: Setup;
  confirmed?: boolean;
  toonAvailable?: boolean;
  warning?: string | null;
  outputFolder?: string | null;
};

type Result = {
  count: number;
  actions: number;
  reviewCount: number;
  overlays: number;
  repaired: number;
  reusedActions: number;
  reusedFrames: number;
  failedActions: number;
  output: string;
  importError?: string;
  rootId: string | null;
};

type Job = {
  id: string;
  status: "running" | "completed" | "failed" | "cancelled";
  cancelRequested: boolean;
  progress: {
    total?: number;
    completed?: number;
    accepted?: number;
    review?: number;
    repaired?: number;
    reusedActions?: number;
    shot?: string;
  };
  result?: Result;
  error?: string;
};

type Session = { roleFolder: string; outputFolder: string; model?: string; jobId?: string };

const STORAGE = "silverbench.characterDataset";
const jobPath = (id: string) => `/character-renders/jobs/${encodeURIComponent(id)}`;
const getJob = (id: string) => galleryRequest<Job>(jobPath(id));

function lastSession(workspace?: LoraWorkspace): Session {
  const defaults = workspace ? {
    roleFolder: workspace.resolved.roleFolder, outputFolder: workspace.resolved.render, model: workspace.resolved.model
  } : { roleFolder: "", outputFolder: "" };
  try {
    if (workspace) {
      const jobId = window.localStorage.getItem(`${STORAGE}.job.${workspace.folder}.${workspace.revision}`);
      return { ...defaults, jobId: jobId || undefined };
    }
    const saved: Session = { ...defaults, ...JSON.parse(window.localStorage.getItem(STORAGE) || "{}") };
    return saved.jobId ? saved : { ...saved, outputFolder: "" };
  } catch {
    return defaults;
  }
}

export function CharacterDatasetDialog({
  onClose,
  onAdded,
  workspace
}: {
  onClose: () => void;
  onAdded: (rootId: string, count: number) => void;
  workspace?: LoraWorkspace;
}) {
  const [paths, setPaths] = useState<Session>(() => lastSession(workspace));
  const [inspection, setInspection] = useState<Inspection>();
  const [setup, setSetup] = useState<Setup>();
  const [job, setJob] = useState<Job>();
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const finished = useRef<string>();
  const [initialJob] = useState(paths.jobId);
  const running = job?.status === "running";
  const restoring = Boolean(paths.jobId && !job);
  const locked = working || running || restoring;
  const p = job?.progress;
  const rig = inspection?.rigs?.find((item) => item.name === setup?.rig);

  const finish = useCallback((done: Job) => {
    if (finished.current === done.id) return;
    finished.current = done.id;
    if (done.status === "failed") setError(done.error || "任务未完成。");
    if (done.result?.rootId) onAdded(done.result.rootId, done.result.count);
  }, [onAdded]);

  const finishRef = useRef(finish);
  useEffect(() => { finishRef.current = finish; }, [finish]);

  useEffect(() => {
    if (!initialJob) return;
    let mounted = true;
    getJob(initialJob).then((value) => {
      if (!mounted) return;
      setJob(value);
      if (workspace && value.status !== "running") finishRef.current(value);
    }).catch(() => {
      if (!mounted) return;
      setPaths((previous) => ({ ...previous, jobId: undefined, outputFolder: workspace ? previous.outputFolder : "" }));
      setError("无法读取上次任务，请核对输出目录后再继续。");
    });
    return () => { mounted = false; };
  }, [initialJob, workspace]);

  useEffect(() => {
    try {
      if (!workspace) window.localStorage.setItem(STORAGE, JSON.stringify(paths));
      else {
        const key = `${STORAGE}.job.${workspace.folder}.${workspace.revision}`;
        if (paths.jobId && (running || restoring)) window.localStorage.setItem(key, paths.jobId);
        else window.localStorage.removeItem(key);
      }
    }
    catch { /* preferences only */ }
  }, [paths, workspace, running, restoring]);

  const onPollError = useCallback((reason: unknown) => setError(errorText(reason)), []);
  usePollingJob({ job, pollMs: 550, getJob, onUpdate: setJob, onError: onPollError, onTerminal: finish });

  async function launch(model: string, profile: Setup, outputFolder = paths.outputFolder.trim()) {
    const next = await galleryRequest<Job>("/character-datasets/start", {
      roleFolder: paths.roleFolder.trim(), outputFolder, model, setup: profile,
      workspaceFolder: workspace?.folder, workspaceRevision: workspace?.revision
    });
    setPaths((previous) => ({ ...previous, outputFolder, model, jobId: next.id }));
    setJob(next);
    if (next.status !== "running") finish(next);
  }

  async function submit() {
    if (locked) return;
    setWorking(true);
    setError("");
    try {
      if (inspection?.model && setup) {
        await launch(inspection.model, setup);
      } else {
        const found = await galleryRequest<Inspection>("/character-datasets/inspect", {
          roleFolder: paths.roleFolder.trim(), model: paths.model || undefined
        });
        setInspection(found);
        const outputFolder = paths.outputFolder.trim() || found.outputFolder || "";
        if (outputFolder !== paths.outputFolder) {
          setPaths((previous) => ({ ...previous, outputFolder }));
        }
        setSetup(found.setup && workspace ? { ...found.setup, trigger: workspace.document.character.trigger,
          outfitTrigger: workspace.document.character.outfitTrigger } : found.setup);
        const currentRig = found.rigs?.find((item) => item.name === found.setup?.rig);
        if (outputFolder && found.confirmed && found.model && found.setup && !currentRig?.aegisforge && !found.warning) {
          await launch(found.model, found.setup, outputFolder);
        }
      }
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setWorking(false);
    }
  }

  async function stop() {
    if (!job || !running) return;
    try {
      const next = await galleryRequest<Job>(jobPath(job.id) + "/cancel", {});
      setJob(next);
      if (next.status !== "running") finish(next);
    } catch (reason) {
      setError(errorText(reason));
    }
  }

  function chooseFolder(roleFolder: string) {
    setPaths((previous) => ({ ...previous, roleFolder, outputFolder: "", model: undefined, jobId: undefined }));
    setInspection(undefined);
    setSetup(undefined);
    setJob(undefined);
  }

  function field(name: keyof Setup, title: string, values: string[], empty = false) {
    if (!setup) return null;
    return (
      <label className="gal-field">
        {title}
        <select value={String(setup[name] || "")}
          onChange={(event) => setSetup({ ...setup, [name]: event.target.value })}>
          <option value="" disabled={!empty}>{empty ? "自动或无" : "请选择"}</option>
          {values.map((value) => <option value={value} key={value}>{value}</option>)}
        </select>
      </label>
    );
  }

  const startLabel = job?.status === "cancelled" || job?.status === "failed" || job?.result?.failedActions
    ? "继续生成"
    : inspection && !inspection.model ? "检查所选模型" : "生成训练集";

  return (
    <Dialog title="从角色文件夹生成训练集" wide onClose={() => { if (!working) onClose(); }}
      footer={
        <>
          {running ? (
            <button type="button" onClick={() => void stop()} disabled={job.cancelRequested}>
              {job.cancelRequested ? "正在停止…" : "停止"}
            </button>
          ) : null}
          <button type="button" className="ui-btn--solid" onClick={() => void submit()}
            disabled={locked || Boolean(workspace && workspace.machine.id !== workspace.assignment.prepare)
              || !paths.roleFolder.trim()
              || Boolean(inspection && !inspection.model && !paths.model)
              || Boolean(inspection?.model && setup && (!paths.outputFolder.trim() || !setup.head || !setup.detail || !setup.trigger.trim()))}>
            {restoring ? "正在恢复任务…" : working ? "正在读取角色包…" : startLabel}
          </button>
        </>
      }
    >
      {workspace ? <p>{workspace.document.name} · {workspace.document.version} · {workspace.document.sampleActions === null ? "全部动作" : "前 " + workspace.document.sampleActions + " 个身体动作"} · {workspace.assignment.prepare}</p> : null}
      <PathField label="角色文件夹" value={paths.roleFolder} onChange={chooseFolder} disabled={locked || Boolean(workspace)} />
      <PathField label="输出文件夹" hint={inspection?.model && !paths.outputFolder.trim() ? "请选择独立的输出目录后再生成训练集。" : undefined} value={paths.outputFolder} disabled={locked || Boolean(workspace)}
        onChange={(outputFolder) => {
          setPaths((previous) => ({ ...previous, outputFolder, jobId: undefined }));
          setJob(undefined);
        }} />

      {inspection && inspection.files.length > 1 ? (
        <label className="gal-field">
          主 .blend
          <select value={inspection.model ?? paths.model ?? ""} disabled={locked || Boolean(workspace)} onChange={(event) => {
            setPaths({ ...paths, model: event.target.value });
            setInspection({ files: inspection.files });
            setSetup(undefined);
          }}>
            <option value="" disabled>选择角色主文件</option>
            {inspection.files.map((file) => <option value={file} key={file}>{file}</option>)}
          </select>
        </label>
      ) : null}

      {inspection?.warning ? <p role="status">{inspection.warning}</p> : null}
      {inspection?.model && setup && rig && !locked ? (
        <details open={!inspection.confirmed || Boolean(rig.aegisforge) || undefined}>
          <summary data-explorer-path={`${paths.roleFolder}/${inspection.model}`}>{inspection.model} · {rig.actions} 个身体动作 · {rig.overlays} 个叠加条目</summary>
          <div className="gal-dataset-profile">
            <label className="gal-field">
              主骨架
              <select value={setup.rig} onChange={(event) => {
                const picked = inspection.rigs?.find((item) => item.name === event.target.value);
                if (picked) setSetup({ ...setup, ...picked.suggested, partTraining: picked.suggested.partTraining,
                  partTags: inspection.setup?.rig === picked.name ? inspection.setup.partTags : undefined });
              }}>
                {inspection.rigs?.map((item) => <option value={item.name} key={item.name}>{item.name}</option>)}
              </select>
            </label>
            <label className="gal-field">
              角色触发词
              <input value={setup.trigger} spellCheck={false} disabled={Boolean(workspace)} onChange={(event) => setSetup({ ...setup, trigger: event.target.value })} />
            </label>
            {field("head", "头部锚点", rig.bones)}
            {field("detail", "特写锚点", rig.bones)}
            {field("left", "左肩朝向参考", rig.bones, true)}
            {field("right", "右肩朝向参考", rig.bones, true)}
            <label className="ui-field">
              <span className="ui-field__label">服装触发词（可选）</span>
              <input value={setup.outfitTrigger ?? ""} spellCheck={false} disabled={Boolean(workspace)}
                onChange={(event) => setSetup({ ...setup, outfitTrigger: event.target.value })} />
            </label>
            {!rig.aegisforge && field("mask", "眼罩网格", rig.meshes, true)}
            {field("eyes", "眼部网格", rig.meshes, true)}
            {field("landmarks", "双眼可见性参考网格", rig.meshes, true)}
            {field("faceMesh", "脸部材质网格", rig.meshes, true)}
            <label className="gal-check">
              <input type="checkbox" checked={setup.toon} disabled={!inspection.toonAvailable}
                onChange={(event) => setSetup({ ...setup, toon: event.target.checked })} /> Toon
            </label>
          </div>
          {rig.aegisforge?.parts.map((part) => (
            <fieldset className="gal-dataset-profile" key={`${rig.name}/${part.id}`}>
              <legend title={part.meshes.join(", ")}>
                {part.name_zh || part.id} · 默认{part.default === "hidden" ? "隐藏" : "显示"}
                {part.group ? ` · 互斥组 ${part.group}` : ""}
              </legend>
              <label className="gal-field">
                训练出图
                <select value={setup.partTraining?.[part.id] ?? part.train} onChange={(event) => setSetup({
                  ...setup, partTraining: { ...setup.partTraining, [part.id]: event.target.value as PartTraining }
                })}>
                  <option value="toggle">成对出图</option>
                  <option value="on">仅显示</option>
                  <option value="off">仅隐藏</option>
                </select>
              </label>
              {(["tags_on", "tags_off"] as const).map((state) => (
                <label className="gal-field" key={state}>
                  {state === "tags_on" ? "显示时标签" : "隐藏时标签"}（逗号分隔）
                  <input spellCheck={false} defaultValue={(setup.partTags?.[part.id]?.[state] ?? part[state] ?? []).join(", ")}
                    onChange={(event) => {
                      const tags = event.target.value.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean);
                      setSetup({ ...setup, partTags: { ...setup.partTags, [part.id]: { ...setup.partTags?.[part.id], [state]: tags } } });
                    }} />
                </label>
              ))}
            </fieldset>
          ))}
          {rig.aegisforge?.hidden_meshes.length ? <p>始终隐藏 · {rig.aegisforge.hidden_meshes.join("、")}</p> : null}
        </details>
      ) : null}

      {running || working ? (
        <div className="gal-character-render__progress" role="status">
          <progress aria-label="全动作进度" max={p?.total || 1} value={p?.total ? p.completed ?? 0 : undefined} />
          <span>{p?.total ? `${p.completed ?? 0} / ${p.total} 个动作 · ${p.accepted ?? 0} 张通过 · ${p.review ?? 0} 张待审`
            : working ? "正在读取角色包…" : "Blender 正在装配角色…"}</span>
          {p?.shot ? <span>{p.shot}{p.reusedActions ? ` · 复用 ${p.reusedActions} 个动作` : ""}</span> : null}
        </div>
      ) : null}

      {job?.status === "cancelled" ? <span role="status">已停止。在同一目录选择「继续生成」可复用已完成的图。</span> : null}
      {job?.result ? (
        <div className="gal-character-render__progress" role="status">
          <strong>{job.result.failedActions ? "有动作待重试" : "训练集已导出"}</strong>
          <span>{job.result.actions} 个动作 · {job.result.count} 张训练图 · {job.result.reviewCount} 张待审 · {job.result.overlays} 张叠加审阅图</span>
          <span>自动补渲 {job.result.repaired} 张 · 复用 {job.result.reusedFrames} 张</span>
          <code>{job.result.output}</code>
          {job.result.failedActions ? <span>{job.result.failedActions} 个动作待重试，详情见导出目录的任务清单。</span> : null}
          {job.result.importError ? <span>{job.result.importError}</span> : null}
          {job.result.rootId ? <span>入库后自动运行 WD 和 PixAI 打标，进度见图库任务列表。</span> : null}
        </div>
      ) : null}
      {error ? <div role="alert" className="gal-character-render__error">{error}</div> : null}
    </Dialog>
  );
}
