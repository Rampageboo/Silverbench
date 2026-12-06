import { useCallback, useState } from "react";
import { PathField } from "../../components/PathField";
import { usePollingJob } from "../../hooks/usePollingJob";
import { Dialog } from "./GalleryDialogs";
import { galleryRequest, type PromptOptions } from "./galleryApi";
import { errorText } from "./useGallery";

export type ArchiveOperation = "seal" | "restore";

type Job = {
  id: string;
  status: "running" | "completed" | "failed" | "cancelled";
  progress?: { total?: number; completed?: number; shot?: string };
  error?: string;
  result?: {
    archive?: string;
    output?: string;
    count: number;
    verified?: boolean;
    mismatches?: { shot: string; reasons: string[] }[];
  };
};

const jobPath = (id: string) => `/character-renders/jobs/${encodeURIComponent(id)}`;
const getJob = (id: string) => galleryRequest<Job>(jobPath(id));

export function DatasetArchiveDialog({
  operation, dataset, selected, options, onClose
}: {
  operation: ArchiveOperation;
  dataset?: string;
  selected: string[];
  options: PromptOptions;
  onClose: () => void;
}) {
  const sealing = operation === "seal";
  const [source, setSource] = useState(sealing ? dataset ?? "" : "");
  const [parent, setParent] = useState("");
  const [name, setName] = useState(sealing ? "dataset-archive" : "restored-dataset");
  const [job, setJob] = useState<Job>();
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const running = job?.status === "running";
  const busy = sending || running;
  const title = sealing ? "封存数据集" : "恢复数据集";
  const pollError = useCallback((error: unknown) => setError(errorText(error)), []);
  usePollingJob({ job, getJob, pollMs: 700, onUpdate: setJob, onError: pollError });
  const validName = Boolean(name.trim() && !/[\\/:*?"<>|]/.test(name) && !/^\.{1,2}$/.test(name.trim()));

  async function submit() {
    setSending(true);
    setError("");
    const destination = `${parent.trim().replace(/[\\/]+$/, "")}/${name.trim()}`;
    try {
      setJob(await galleryRequest<Job>("/character-datasets/archive", sealing
        ? { operation, datasetFolder: source.trim(), archiveFolder: destination,
            assetIds: selected.length ? selected : undefined, options }
        : { operation, archiveFolder: source.trim(), outputFolder: destination }));
    } catch (error) {
      setError(errorText(error));
    } finally {
      setSending(false);
    }
  }

  async function stop() {
    if (!job) return;
    try {
      setJob(await galleryRequest<Job>(jobPath(job.id) + "/cancel", {}));
    } catch (error) {
      setError(errorText(error));
    }
  }

  return (
    <Dialog title={title} onClose={busy ? () => {} : onClose} footer={
      <>
        {running ? <button type="button" onClick={() => void stop()}>停止</button> :
          <button type="button" disabled={sending} onClick={onClose}>关闭</button>}
        <button type="button" className="ui-btn--solid" disabled={busy || !validName || !source.trim() || !parent.trim()}
          onClick={() => void submit()}>{title}</button>
      </>
    }>
      <PathField label={sealing ? "已完成的渲染目录" : "封存目录"} value={source} disabled={busy} onChange={setSource} />
      <PathField label="保存到" value={parent} disabled={busy} onChange={setParent} />
      <label className="ui-field">
        <span className="ui-field__label">新目录名称</span>
        <input value={name} disabled={busy} onChange={(event) => setName(event.target.value)} />
      </label>
      {sealing ? <span>{selected.length ? `封存所选的 ${selected.length} 张图` : "封存已通过质检的整批图"}</span> : null}
      {busy ? (
        <div className="gal-character-render__progress" role="status">
          <progress aria-label={title} max={job?.progress?.total || 1}
            value={job?.progress?.total ? (job.progress.completed ?? 0) : undefined} />
          <span>{job?.progress?.shot || (sealing ? "正在保存配方和原料…" : "正在重渲并校验…")}</span>
        </div>
      ) : null}
      {job?.status === "cancelled" ? <div role="status">任务已停止。</div> : null}
      {job?.result ? (
        <div className="gal-character-render__progress" role="status">
          {sealing ? <strong>已封存 {job.result.count} 张图的配方和文字。请恢复校验后再清理原图。</strong>
            : <strong>{job.result.verified ? `${job.result.count} 张图像素一致，两套 caption 已配对。` : "有镜头未通过恢复校验"}</strong>}
          {job.result.output || job.result.archive ? <code>{job.result.output || job.result.archive}</code> : null}
          {job.result.mismatches?.map((item) => <span key={item.shot}>{item.shot} · {item.reasons.join("、")}</span>)}
        </div>
      ) : null}
      {error || job?.error ? <div className="ui-error" role="alert">{error || job?.error}</div> : null}
    </Dialog>
  );
}
