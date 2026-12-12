import { useCallback, useEffect, useRef, useState } from "react";
import { usePollingJob } from "../../hooks/usePollingJob";
import { PathField } from "../../components/PathField";
import { Dialog } from "./GalleryDialogs";
import { galleryRequest, galleryRenderImageUrl } from "./galleryApi";
import { errorText } from "./useGallery";

type Camera = { id: string; label: string; frames: number[] };
type Action = { id: string; label: string; frames: number[]; cameras: Camera[] };
type Profile = { id: string; label: string; supportsToon: boolean; trainingCount: number; actions: Action[]; parts: { id: string; label: string; visible: boolean }[] };
type Options = { blenderAvailable: boolean; toonAvailable: boolean; modelsRoot: string; profiles: Profile[] };
type RenderResult = {
  renderId: string;
  action: string;
  filename: string;
  rootId: string | null;
  count?: number | null;
  reviewCount: number;
  repaired: number;
  previewAccepted: boolean;
  qa: { final?: { foreground: number } };
};

type RenderJob = {
  id: string;
  status: "running" | "completed" | "failed" | "cancelled";
  progress: { total?: number; completed?: number; repaired?: number; review?: number };
  cancelRequested: boolean;
  result?: RenderResult;
  error?: string;
};

const getRenderJob = (id: string) => galleryRequest<RenderJob>(`/character-renders/jobs/${encodeURIComponent(id)}`);


export function CharacterRenderDialog({
  onClose,
  onAdded
}: {
  onClose: () => void;
  onAdded: (rootId: string, count?: number, review?: number) => void;
}) {
  const [options, setOptions] = useState<Options>();
  const [modelsRoot, setModelsRoot] = useState<string>();
  const [profileId, setProfileId] = useState("");
  const [actionId, setActionId] = useState("");
  const [frameId, setFrameId] = useState<number>();
  const [cameraId, setCameraId] = useState("");
  const [parts, setParts] = useState<Record<string, boolean>>({});
  const [toon, setToon] = useState(false);
  const [pending, setPending] = useState<"preview" | "add" | "balanced">();
  const [preview, setPreview] = useState<{ key: string; url: string; result: RenderResult }>();
  const [job, setJob] = useState<RenderJob>();
  const finishedJob = useRef<string>();
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    galleryRequest<Options>("/character-renders", undefined, controller.signal).then(
      setOptions,
      (reason) => { if (!controller.signal.aborted) setError(errorText(reason)); }
    );
    return () => controller.abort();
  }, []);

  const profile = options?.profiles.find((entry) => entry.id === profileId) ?? options?.profiles[0];
  const action = profile?.actions.find((entry) => entry.id === actionId) ?? profile?.actions[0];
  const frame = frameId !== undefined && action?.frames.includes(frameId) ? frameId : action?.frames[0];
  const cameras = action?.cameras.filter((entry) => frame !== undefined && entry.frames.includes(frame)) ?? [];
  const camera = cameras.find((entry) => entry.id === cameraId) ?? cameras.find((entry) => entry.id === "face-detail") ?? cameras[0];
  const root = modelsRoot ?? options?.modelsRoot ?? "";
  const key = JSON.stringify([profile?.id, action?.id, frame, camera?.id, root, parts, toon]);
  const canRender = options?.blenderAvailable && profile && action && camera && frame !== undefined && root.trim();

  const finish = useCallback((final: RenderJob) => {
    if (finishedJob.current === final.id) return;
    finishedJob.current = final.id;
    setPending(undefined);
    if (final.status === "completed" && final.result) {
      const rendered = final.result;
      setPreview({ key, url: galleryRenderImageUrl(rendered.renderId, rendered.action, rendered.filename), result: rendered });
      if (rendered.rootId) onAdded(rendered.rootId, rendered.count ?? undefined, rendered.reviewCount);
      if (rendered.reviewCount) setNotice(`${rendered.reviewCount} 张已放入待审，留在训练图集之外。`);
    } else if (final.status === "cancelled") {
      setNotice("渲染已停止。再次提交相同配置可复用已完成的镜头。");
    } else {
      setError(final.error || "渲染未完成。");
    }
  }, [key, onAdded]);

  const pollError = useCallback((reason: unknown) => setError(errorText(reason)), []);
  usePollingJob({ job, pollMs: 450, getJob: getRenderJob, onUpdate: setJob, onError: pollError, onTerminal: finish });

  async function stop() {
    if (!job) return;
    try {
      const next = await galleryRequest<RenderJob>(`/character-renders/jobs/${encodeURIComponent(job.id)}/cancel`, {});
      setJob(next);
      if (next.status !== "running") finish(next);
    } catch (reason) {
      setError(errorText(reason));
    }
  }

  async function submit(add: boolean, balanced = false) {
    if (!profile || !action || !camera || frame === undefined || pending) return;
    setPending(balanced ? "balanced" : add ? "add" : "preview");
    setError("");
    setNotice("");
    setJob(undefined);
    try {
      const started = await galleryRequest<RenderJob>("/character-renders/start", {
        modelsRoot: root.trim(), profile: profile.id, action: action.id, frame,
        camera: camera.id, parts, shader: toon ? "toon" : "original", addToGallery: add, balancedTraining: balanced
      });
      setJob(started);
      if (started.status !== "running") finish(started);
    } catch (reason) {
      setError(errorText(reason));
      setPending(undefined);
    }
  }

  return (
    <Dialog
      title="角色渲染"
      wide
      onClose={() => { if (!pending) onClose(); }}
      footer={
        <>
          {pending && job ? (
            <button type="button" onClick={() => void stop()} disabled={job.cancelRequested}>
              {job.cancelRequested ? "正在停止…" : "停止渲染"}
            </button>
          ) : null}
          <button type="button" onClick={() => void submit(false)} disabled={!canRender || Boolean(pending)}>
            {pending === "preview" ? "正在渲染预览…" : "渲染预览"}
          </button>
          {profile && profile.trainingCount > 0 ? (
            <button type="button" onClick={() => void submit(true, true)}
              disabled={!canRender || !options?.toonAvailable || Boolean(pending)}
              title="固定 Toon，按动作和景别成对渲染戴眼罩和露眼，自动写 caption">
              {pending === "balanced" ? "正在配平出图…" : `配平训练图 · ${profile.trainingCount} 张`}
            </button>
          ) : null}
          <button type="button" className="ui-btn--solid" onClick={() => void submit(true)}
            disabled={!canRender || Boolean(pending)}>
            {pending === "add" ? "正在渲染动作…" : "渲染动作并入库"}
          </button>
        </>
      }
    >
      {!options && !error ? <div role="status">正在读取角色配置…</div> : null}
      {options && !options.blenderAvailable ? <div role="alert">这台电脑没有找到 Blender。</div> : null}
      {options && !profile ? <div role="alert">没有带部件开关的角色配置。</div> : null}
      {profile && action ? (
        <div className="gal-character-render">
          <div className="gal-character-render__preview" aria-busy={Boolean(pending)}>
            {!pending && preview?.key === key ? (
              <img src={preview.url} alt={`渲染预览 · ${profile.label} · ${action.label} · 第 ${frame} 帧`}
                data-explorer-render={`${preview.result.renderId}/${preview.result.action}/${preview.result.filename}`} />
            ) : (
              <span role="status">{pending ? "Blender 后台渲染中…" : "渲染预览可检查当前部件和机位。"}</span>
            )}
          </div>
          <div className="gal-character-render__fields">
            <label className="gal-field">
              角色
              <select value={profile.id} disabled={Boolean(pending)} onChange={(event) => {
                setProfileId(event.target.value);
                setActionId("");
                setFrameId(undefined);
                setCameraId("");
                setParts({});
                setToon(false);
              }}>
                {options?.profiles.map((entry) => <option value={entry.id} key={entry.id}>{entry.label}</option>)}
              </select>
            </label>
            <label className="gal-field">
              动作
              <select value={action.id} disabled={Boolean(pending)} onChange={(event) => {
                setActionId(event.target.value);
                setFrameId(undefined);
                setCameraId("");
              }}>
                {profile.actions.map((entry) => <option value={entry.id} key={entry.id}>{entry.label}</option>)}
              </select>
            </label>
            <div className="gal-character-render__shot">
              <label className="gal-field">
                关键帧
                <select value={frame} disabled={Boolean(pending)} onChange={(event) => setFrameId(Number(event.target.value))}>
                  {action.frames.map((entry) => <option value={entry} key={entry}>{entry}</option>)}
                </select>
              </label>
              <label className="gal-field">
                机位
                <select value={camera?.id ?? ""} disabled={Boolean(pending)} onChange={(event) => setCameraId(event.target.value)}>
                  {cameras.map((entry) => <option value={entry.id} key={entry.id}>{entry.label}</option>)}
                </select>
              </label>
            </div>
            {profile.supportsToon ? (
              <fieldset className="gal-character-render__parts" disabled={Boolean(pending) || !options?.toonAvailable}>
                <legend>材质</legend>
                <label className="gal-character-render__part">
                  <span>Toon</span>
                  <span className="gal-character-render__part-state" aria-hidden="true">
                    {pending === "balanced" ? "固定 Toon" : toon ? "开启" : "原材质"}
                  </span>
                  <input type="checkbox" role="switch" aria-label="Toon" checked={pending === "balanced" || toon}
                    onChange={(event) => setToon(event.target.checked)} />
                </label>
                {!options?.toonAvailable ? <span role="status">未找到 NAS Toon 模块</span> : null}
              </fieldset>
            ) : null}
            <fieldset className="gal-character-render__parts" disabled={Boolean(pending)}>
              <legend>角色部件</legend>
              {profile.parts.map((part) => {
                const shown = parts[part.id] ?? part.visible;
                return (
                  <label className="gal-character-render__part" key={part.id}>
                    <span>{part.label}</span>
                    <span className="gal-character-render__part-state" aria-hidden="true">{shown ? "显示" : "隐藏"}</span>
                    <input type="checkbox" role="switch" aria-label={part.label} checked={shown}
                      onChange={(event) => {
                        const checked = event.target.checked;
                        setParts((current) => ({ ...current, [part.id]: checked }));
                      }} />
                  </label>
                );
              })}
            </fieldset>
            <details open={!root || undefined}>
              <summary>Models 路径</summary>
              <PathField label="NAS Models 文件夹" value={root} onChange={setModelsRoot} disabled={Boolean(pending)} />
            </details>
          </div>
        </div>
      ) : null}
      {pending ? (
        <div className="gal-character-render__progress" role="status">
          <progress aria-label="渲染进度" max={job?.progress.total || 1}
            value={job?.progress.total ? job.progress.completed || 0 : undefined} />
          <span>
            {job?.progress.total ? `${job.progress.completed ?? 0} / ${job.progress.total} 张` : "正在加载 Blender 和角色"}
            {job?.progress.repaired ? ` · 已补渲 ${job.progress.repaired} 张` : ""}
            {job?.progress.review ? ` · 待审 ${job.progress.review} 张` : ""}
          </span>
        </div>
      ) : null}
      {!pending && preview?.key === key && preview.result.qa.final ? (
        <div className="gal-character-render__progress">
          主体实像素占比 {Math.round(preview.result.qa.final.foreground * 100)}%
          {preview.result.previewAccepted ? "" : " · 待审"}
        </div>
      ) : null}
      {notice ? <div role="status">{notice}</div> : null}
      {error ? <div role="alert" className="gal-character-render__error">{error}</div> : null}
    </Dialog>
  );
}
