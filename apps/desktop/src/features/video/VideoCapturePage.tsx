import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useWorkspace } from "../../app/useWorkspace";
import { JobStatusPanel } from "../../components/workbench/JobStatusPanel";
import { LogPanel } from "../../components/workbench/LogPanel";
import { useRunWithConfirm } from "../../components/workbench/useRunWithConfirm";
import { useToast } from "../../components/useToast";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { errMessage } from "../../lib/errors";
import { workspaceAbsolute } from "../../workspace/layout";
import {
  IconAlert,
  IconBox,
  IconCheck,
  IconChevronRight,
  IconClose,
  IconDownload,
  IconFolder,
  IconFolderPlus,
  IconPlus,
  IconVideo
} from "../../ui/icons";
import {
  cancelCaptureJob,
  chooseVideoFiles,
  chooseVideoOutputFolder,
  getCaptureJob,
  getVideoFrameBase64,
  listWorkspaceVideos,
  loadVideoWorkspace,
  openVideoOutputFolder,
  saveVideoFrame,
  startCaptureJobs,
  type CaptureJob,
  type VideoItem,
  type VideoSegment as CaptureSegment
} from "./videoCaptureApi";
import {
  WORKSPACE_MEDIA_CHANGED_EVENT,
  isSameWorkspaceRoot,
  isWorkspaceMediaChangedEvent
} from "../shared/mediaEvents";
import {
  loadVideoSegmentManifest,
  saveVideoSegmentManifest,
  type VideoSegmentManifest,
  type VideoSegment as ManifestSegment
} from "./videoSegmentApi";
import { createVideoSegment, videoSegmentManifestPath } from "./videoSegmentDomain";
import { captureSegmentsFromManifest, commitNumberDraft, updateVideoCaptureSegment } from "./videoCaptureDomain";
import "./video.css";

type Props = {
  onReady?: () => void;
  active?: boolean;
};

type ImageFormat = "jpg" | "png";
type PageTab = "segments" | "export";
type VideoMode = "quick" | "workspace";

const PREVIEW_DEBOUNCE_MS = 160;
const PREVIEW_MAX_EDGE = 1280;
const EMPTY_VIDEOS: VideoItem[] = [];

type PreviewFrame = { path: string; time: number; data: string; error: string };

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

function clamp(value: number, min: number, max: number) {
  if (!Number.isFinite(value)) return min;
  return Math.max(min, Math.min(max, value));
}

function formatClock(seconds: number) {
  const milliseconds = secondsToMs(Number.isFinite(seconds) ? Math.max(0, seconds) : 0);
  const whole = Math.floor(milliseconds / 1000);
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = whole % 60;
  const ms = milliseconds % 1000;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(ms).padStart(3, "0")}`;
}

function msToSeconds(ms: number) {
  return ms / 1000;
}

function secondsToMs(seconds: number) {
  return Math.round(seconds * 1000);
}

function defaultCaptureSegments(duration: number): CaptureSegment[] {
  return duration > 0 ? [{ start: 0, end: duration, interval: 1 }] : [];
}

function normalizeVideo(item: VideoItem): VideoItem {
  const duration = Number(item.duration) || 0;
  const rawSegments = item.segments?.length ? item.segments : defaultCaptureSegments(duration);
  const segments = rawSegments
    .map((segment) => ({
      start: clamp(Number(segment.start), 0, duration),
      end: clamp(Number(segment.end), 0, duration),
      interval: Math.max(0.001, Number(segment.interval) || 1)
    }))
    .filter((segment) => segment.end >= segment.start);
  return { ...item, duration, width: Number(item.width) || 0, height: Number(item.height) || 0, segments };
}

function mergeVideoItems(existing: VideoItem[], incoming: VideoItem[]) {
  const known = new Set(existing.map((item) => item.path));
  const added = incoming.filter((item) => item.path && !known.has(item.path));
  return added.length ? [...existing, ...added] : existing;
}

function frameCount(segments: CaptureSegment[]) {
  return segments.reduce((sum, segment) => {
    if (segment.interval <= 0 || segment.end < segment.start) return sum;
    return sum + Math.floor((segment.end - segment.start + 0.001) / segment.interval + 1e-9) + 1;
  }, 0);
}

function durationLabel(seg: ManifestSegment) {
  const dur = Math.max(0, seg.endMs - seg.startMs);
  return formatClock(dur / 1000);
}

type CommittedNumberInputProps = {
  value: number;
  min: number;
  max?: number;
  step: number;
  disabled: boolean;
  onCommit: (value: number) => void;
  label?: string;
};

function CommittedNumberInput({ value, min, max, step, disabled, onCommit, label }: CommittedNumberInputProps) {
  const [draft, setDraft] = useState(String(value));
  const [editing, setEditing] = useState(false);

  useEffect(() => {
    if (!editing) setDraft(String(value));
  }, [editing, value]);

  function commit() {
    const next = commitNumberDraft(draft, value, min, max);
    setEditing(false);
    setDraft(String(next));
    if (next !== value) onCommit(next);
  }

  return (
    <input
      type="number"
      aria-label={label}
      step={step}
      min={min}
      max={max}
      value={draft}
      disabled={disabled}
      onFocus={() => setEditing(true)}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === "Enter") event.currentTarget.blur();
      }}
    />
  );
}

// ---------------------------------------------------------------------------
// Segments tab
// ---------------------------------------------------------------------------

type CapturePreviewProps = {
  sourcePath?: string;
  frame: PreviewFrame | null;
  pending: boolean;
  onRetry: () => void;
};

function CapturePreview({ sourcePath, frame, pending, onRetry }: CapturePreviewProps) {
  return (
    <div className="video-stage" aria-busy={pending} data-explorer-path={sourcePath}>
      {frame?.data ? <img alt="Video frame preview" src={`data:image/jpeg;base64,${frame.data}`} /> : null}
      {pending && !frame?.data ? <div className="empty" role="status">Loading preview…</div> : null}
      {!pending && !frame?.data ? (
        <div className="empty" role="status">
          {frame?.error || "No preview."}
          {frame?.error ? <button type="button" onClick={onRetry}>Retry preview</button> : null}
        </div>
      ) : null}
    </div>
  );
}

type SegmentsTabProps = {
  current: VideoItem | null;
  scrubTime: number;
  setScrubTime: (t: number) => void;
  setIsScrubbing: (v: boolean) => void;
  preview: CapturePreviewProps;
  manifest: VideoSegmentManifest | null;
  saving: boolean;
  onAddSegment: () => void;
  onUpdateSegment: (
    id: string,
    patch: Partial<Pick<ManifestSegment, "startMs" | "endMs" | "label" | "enabled">>
  ) => void;
  onRemoveSegment: (id: string) => void;
  onSetCurrentTime: (seconds: number) => void;
};

function SegmentsTab({
  current,
  scrubTime,
  setScrubTime,
  setIsScrubbing,
  preview,
  manifest,
  saving,
  onAddSegment,
  onUpdateSegment,
  onRemoveSegment,
  onSetCurrentTime
}: SegmentsTabProps) {
  const duration = current?.duration ?? 0;
  const segments = manifest?.segments ?? [];
  function endScrubbing() {
    setIsScrubbing(false);
  }

  return (
    <div className="panel-body video-panel">
      {/* Preview stage */}
      <CapturePreview {...preview} />

      {/* Scrubber */}
      <input
        className="video-scrubber"
        type="range"
        min="0"
        max={duration}
        step="0.001"
        value={scrubTime}
        onChange={(event) => setScrubTime(Number(event.target.value))}
        onPointerDown={() => setIsScrubbing(true)}
        onPointerUp={endScrubbing}
        onPointerCancel={endScrubbing}
        onPointerLeave={endScrubbing}
        disabled={!current}
        aria-label="Video progress"
        data-explorer-path={preview.sourcePath}
      />
      <div className="video-time">
        {formatClock(scrubTime)} / {formatClock(duration)}
      </div>

      {/* Segment manifest panel */}
      <div className="segment-box">
        <div className="row" style={{ alignItems: "center" }}>
          <div className="group-title" style={{ margin: 0 }}>
            Segments
          </div>
          <button type="button" onClick={onAddSegment} disabled={!manifest || saving}>
            Add at Playhead
          </button>
        </div>

        {segments.length === 0 ? (
          <div className="empty" style={{ marginTop: 8 }}>
            No segments yet. Scrub to a point and click "Add at Playhead".
          </div>
        ) : (
          <table style={{ width: "100%", marginTop: 8, borderCollapse: "collapse", fontSize: "0.85em" }}>
            <thead>
              <tr>
                <th style={{ textAlign: "left", paddingBottom: 4 }}>Start</th>
                <th style={{ textAlign: "left", paddingBottom: 4 }}>End</th>
                <th style={{ textAlign: "left", paddingBottom: 4 }}>Duration</th>
                <th style={{ textAlign: "left", paddingBottom: 4 }}>Label</th>
                <th style={{ textAlign: "left", paddingBottom: 4 }}>On</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {segments.map((seg) => (
                <tr key={seg.id} style={{ opacity: seg.enabled ? 1 : 0.5 }}>
                  <td style={{ paddingRight: 4 }}>
                    <input
                      type="number"
                      step="0.001"
                      min="0"
                      max={duration}
                      style={{ width: 80 }}
                      value={msToSeconds(seg.startMs).toFixed(3)}
                      onChange={(e) =>
                        onUpdateSegment(seg.id, { startMs: secondsToMs(Number(e.target.value)) })
                      }
                      disabled={saving}
                    />
                    <button
                      type="button"
                      title="Jump to start"
                      style={{ marginLeft: 2, fontSize: "0.8em" }}
                      onClick={() => onSetCurrentTime(msToSeconds(seg.startMs))}
                    >
                      Go
                    </button>
                  </td>
                  <td style={{ paddingRight: 4 }}>
                    <input
                      type="number"
                      step="0.001"
                      min="0"
                      max={duration}
                      style={{ width: 80 }}
                      value={msToSeconds(seg.endMs).toFixed(3)}
                      onChange={(e) =>
                        onUpdateSegment(seg.id, { endMs: secondsToMs(Number(e.target.value)) })
                      }
                      disabled={saving}
                    />
                    <button
                      type="button"
                      title="Jump to end"
                      style={{ marginLeft: 2, fontSize: "0.8em" }}
                      onClick={() => onSetCurrentTime(msToSeconds(seg.endMs))}
                    >
                      Go
                    </button>
                  </td>
                  <td style={{ paddingRight: 8, whiteSpace: "nowrap" }}>{durationLabel(seg)}</td>
                  <td style={{ paddingRight: 4 }}>
                    <input
                      type="text"
                      style={{ width: 90 }}
                      value={seg.label ?? ""}
                      onChange={(e) => onUpdateSegment(seg.id, { label: e.target.value })}
                      placeholder="optional"
                      disabled={saving}
                    />
                  </td>
                  <td style={{ paddingRight: 4 }}>
                    <input
                      type="checkbox"
                      checked={seg.enabled}
                      onChange={(e) => onUpdateSegment(seg.id, { enabled: e.target.checked })}
                      disabled={saving}
                    />
                  </td>
                  <td>
                    <button
                      type="button"
                      className="danger"
                      onClick={() => onRemoveSegment(seg.id)}
                      disabled={saving}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Export Frames tab
// ---------------------------------------------------------------------------

type ExportStageProps = {
  current: VideoItem | null;
  scrubTime: number;
  setScrubTime: (value: number) => void;
  setIsScrubbing: (value: boolean) => void;
  preview: CapturePreviewProps;
  busy: boolean;
  readySegmentCount: number;
  onUseWorkspaceSegments: () => void;
  onUpdateCaptureSegment: (segmentIndex: number, patch: Partial<CaptureSegment>) => void;
};

function ExportStage({
  current,
  scrubTime,
  setScrubTime,
  setIsScrubbing,
  preview,
  busy,
  readySegmentCount,
  onUseWorkspaceSegments,
  onUpdateCaptureSegment
}: ExportStageProps) {
  const duration = current?.duration ?? 0;

  function endScrubbing() {
    setIsScrubbing(false);
  }

  const segmentSummary = current?.segments.length
    ? current.segments
        .map(
          (seg, i) => `seg${String(i + 1).padStart(2, "0")} ${formatClock(seg.start)}-${formatClock(seg.end)}`
        )
        .join(" · ")
    : "Segments: none";

  return (
    <div className="panel-body video-panel">
      <CapturePreview {...preview} />
      <input
        className="video-scrubber"
        type="range"
        min="0"
        max={duration}
        step="0.001"
        value={scrubTime}
        onChange={(event) => setScrubTime(Number(event.target.value))}
        onPointerDown={() => setIsScrubbing(true)}
        onPointerUp={endScrubbing}
        onPointerCancel={endScrubbing}
        onPointerLeave={endScrubbing}
        disabled={!current}
        aria-label="Video progress"
        data-explorer-path={preview.sourcePath}
      />
      {current ? <p className="video-playhead">{formatClock(scrubTime)} / {formatClock(duration)}</p> : null}
      <div className="segment-box">
        <div className="row">
          <div className="group-title" style={{ margin: 0 }}>
            Export Segments
          </div>
        </div>
        {readySegmentCount > 0 ? (
          <button type="button" onClick={onUseWorkspaceSegments} disabled={busy}>
            Use enabled workspace segments ({readySegmentCount})
          </button>
        ) : null}
        <div className="segment-summary">{segmentSummary}</div>
        {current?.segments.map((segment, index) => (
          <div className="train-grid" key={index} style={{ marginTop: 8 }}>
            <label>
              Start
              <CommittedNumberInput
                step={0.001}
                min={0}
                max={duration}
                value={segment.start}
                disabled={busy}
                onCommit={(value) => onUpdateCaptureSegment(index, { start: value })}
              />
            </label>
            <label>
              End
              <CommittedNumberInput
                step={0.001}
                min={0}
                max={duration}
                value={segment.end}
                disabled={busy}
                onCommit={(value) => onUpdateCaptureSegment(index, { end: value })}
              />
            </label>
            <label>
              Interval (s)
              <CommittedNumberInput
                step={0.001}
                min={0.001}
                value={segment.interval}
                disabled={busy}
                onCommit={(value) => onUpdateCaptureSegment(index, { interval: value })}
              />
            </label>
            <div className="row" style={{ alignItems: "end" }}>
              <span className="hint" style={{ margin: 0 }}>
                {frameCount([segment])} frames
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

type VideoSourceListProps = {
  workspaceRoot: string;
  mode: VideoMode;
  busy: boolean;
  videos: VideoItem[];
  currentIndex: number;
  onModeChange: (mode: VideoMode) => void;
  onAdd: () => void;
  onChooseWorkspace: () => void;
  onSelect: (index: number) => void;
  onRemove: (index: number) => void;
};

function VideoSourceList({
  workspaceRoot, mode, busy, videos, currentIndex, onModeChange, onAdd, onChooseWorkspace, onSelect, onRemove
}: VideoSourceListProps) {
  return (
    <section className="video-inspector__section" aria-labelledby="video-source-heading">
      <div className="video-inspector__heading">
        <h2 id="video-source-heading">视频来源</h2>
        <button type="button" className="ui-btn--ghost video-inspector__action" onClick={onAdd} disabled={busy}>
          <IconPlus /> 添加视频
        </button>
      </div>
      <div className="video-inspector__choice" role="group" aria-label="视频来源模式">
        <button type="button" aria-pressed={mode === "quick"} disabled={busy} onClick={() => onModeChange("quick")}>
          快速导出
        </button>
        <button type="button" aria-pressed={mode === "workspace"} disabled={busy} onClick={() => onModeChange("workspace")}>
          工作区
        </button>
      </div>
      {mode === "workspace" ? (
        <button type="button" className="video-inspector__action" onClick={onChooseWorkspace} disabled={busy}>
          <IconFolderPlus /> 打开工作区
        </button>
      ) : null}
      {videos.length ? (
        <ul className="video-inspector__sources">
          {videos.map((video, index) => (
            <li key={video.path} data-explorer-path={workspaceAbsolute(workspaceRoot, video.path)}>
              <button
                type="button"
                className="video-inspector__source"
                aria-pressed={currentIndex === index}
                title={video.path}
                disabled={busy}
                onClick={() => onSelect(index)}
              >
                <IconVideo />
                <span className="video-inspector__ellipsis">{video.name}</span>
                <span className="video-inspector__duration">{formatClock(video.duration)}</span>
              </button>
              <button
                type="button"
                className="ui-btn--ghost ui-btn--icon video-inspector__remove"
                aria-label={`移除 ${video.name}`}
                onClick={() => onRemove(index)}
                disabled={busy}
              >
                <IconClose size={14} />
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="video-inspector__hint">暂无视频</p>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Page root
// ---------------------------------------------------------------------------

export function VideoCapturePage({ onReady, active = true }: Props) {
  const { workspaceRoot, chooseWorkspaceFolder } = useWorkspace();
  const { showToast } = useToast();
  const runWithConfirm = useRunWithConfirm();

  // Quick Export and Workspace Project intentionally keep separate sessions.
  const [mode, setMode] = useState<VideoMode>("quick");
  const [quickVideos, setQuickVideos] = useState<VideoItem[]>([]);
  const [workspaceVideos, setWorkspaceVideos] = useState<VideoItem[]>([]);
  const [quickCurrentIndex, setQuickCurrentIndex] = useState(-1);
  const [workspaceCurrentIndex, setWorkspaceCurrentIndex] = useState(-1);
  const [quickOutputRoot, setQuickOutputRoot] = useState("");
  const [workspaceOutputRoot, setWorkspaceOutputRoot] = useState("");
  const workspaceOutputOwnerRef = useRef("");
  const workspaceRootRef = useRef(workspaceRoot);
  workspaceRootRef.current = workspaceRoot;
  const [workspaceVideoOwner, setWorkspaceVideoOwner] = useState("");
  const videos = mode === "quick" ? quickVideos : workspaceVideoOwner === workspaceRoot ? workspaceVideos : EMPTY_VIDEOS;
  const setVideos = mode === "quick" ? setQuickVideos : setWorkspaceVideos;
  const currentIndex = mode === "quick" ? quickCurrentIndex : workspaceCurrentIndex;
  const setCurrentIndex = mode === "quick" ? setQuickCurrentIndex : setWorkspaceCurrentIndex;
  const outputRoot = mode === "quick" ? quickOutputRoot : workspaceOutputOwnerRef.current === workspaceRoot ? workspaceOutputRoot : "";
  const setOutputRoot = mode === "quick" ? setQuickOutputRoot : setWorkspaceOutputRoot;

  // Preview state
  const [scrubTime, setScrubTime] = useState(0);
  const [isScrubbing, setIsScrubbing] = useState(false);
  const [previewFrame, setPreviewFrame] = useState<PreviewFrame | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [format, setFormat] = useState<ImageFormat>("png");
  const [deduplicateSimilar, setDeduplicateSimilar] = useState(true);
  const [similarityPercent, setSimilarityPercent] = useState(98);
  // Export state
  const [quickPrefix, setQuickPrefix] = useState("");
  const [workspacePrefix, setWorkspacePrefix] = useState("");
  const prefix = mode === "quick" ? quickPrefix : workspacePrefix;
  const setPrefix = mode === "quick" ? setQuickPrefix : setWorkspacePrefix;
  const [status, setStatus] = useState("请先添加视频。");
  const [log, setLog] = useState("就绪。");
  const [logPath, setLogPath] = useState<string>();
  const jobOutputPathRef = useRef<string>();
  const [job, setJob] = useState<CaptureJob | null>(null);
  const [captureAction, setCaptureAction] = useState<"frame" | "export" | null>(null);
  const captureActionRef = useRef(false);
  const [stopping, setStopping] = useState(false);
  const stoppingRef = useRef(false);

  // Segments tab state
  const [loadedManifest, setLoadedManifest] = useState<VideoSegmentManifest | null>(null);
  const [manifestOwner, setManifestOwner] = useState("");
  const [saving, setSaving] = useState(false);
  const [savedSegmentPath, setSavedSegmentPath] = useState<string>();

  // Page tab
  const [pageTab, setPageTab] = useState<PageTab>("export");

  const debouncedScrubTime = useDebouncedValue(scrubTime, isScrubbing ? PREVIEW_DEBOUNCE_MS : 0);

  const showError = useCallback(
    (err: unknown) => showToast(errMessage(err), { variant: "error" }),
    [showToast]
  );
  const current = currentIndex >= 0 ? videos[currentIndex] ?? null : null;
  const manifest = mode === "workspace" && workspaceRoot === manifestOwner && loadedManifest?.videoPath === current?.path
    ? loadedManifest
    : null;
  const segmentPath = manifest ? workspaceAbsolute(workspaceRoot, videoSegmentManifestPath(manifest.videoPath)) : undefined;
  const running = job?.status === "running";
  const busy = running || captureAction !== null;
  const currentPreview = active && previewFrame?.path === current?.path ? previewFrame : null;
  const preview: CapturePreviewProps = {
    sourcePath: current?.path ? workspaceAbsolute(workspaceRoot, current.path) : undefined,
    frame: currentPreview?.error && currentPreview.time !== scrubTime ? null : currentPreview,
    pending: Boolean(active && current && currentPreview?.time !== scrubTime),
    onRetry: () => {
      setPreviewFrame(null);
      setPreviewAttempt((attempt) => attempt + 1);
    }
  };
  const totalFrames = useMemo(() => videos.reduce((sum, v) => sum + frameCount(v.segments), 0), [videos]);
  const currentFrames = useMemo(() => frameCount(current?.segments ?? []), [current]);

  const loadWorkspaceVideos = useCallback(
    async (options: { replace?: boolean; silent?: boolean } = {}) => {
      const root = workspaceRoot.trim();
      if (!root) {
        setWorkspaceVideos([]);
        setWorkspaceCurrentIndex(-1);
        return [];
      }
      try {
        const workspaceVideos = (await listWorkspaceVideos(root))
          .filter((item) => item.ok !== false && item.path)
          .map(normalizeVideo);
        if (workspaceRootRef.current.trim() !== root) return [];
        setWorkspaceVideoOwner(workspaceRoot);
        setWorkspaceVideos((items) =>
          options.replace ? workspaceVideos : mergeVideoItems(items, workspaceVideos)
        );
        setWorkspaceCurrentIndex((index) => {
          if (options.replace) {
            if (!workspaceVideos.length) return -1;
            return 0;
          }
          return index >= 0 ? index : workspaceVideos.length ? 0 : -1;
        });
        return workspaceVideos;
      } catch (err) {
        if (!options.silent) showError(err);
        return [];
      }
    },
    [showError, workspaceRoot]
  );

  // Load workspace info on mount / workspace change
  useEffect(() => {
    if (mode === "quick") {
      onReady?.();
      return;
    }
    let cancelled = false;
    async function load() {
      if (!workspaceRoot.trim()) {
        onReady?.();
        return;
      }
      try {
        const info = await loadVideoWorkspace(workspaceRoot);
        if (cancelled) return;
        const workspaceChanged = workspaceOutputOwnerRef.current !== workspaceRoot;
        if (workspaceChanged) {
          setScrubTime(0);
          setWorkspaceVideoOwner(workspaceRoot);
          setWorkspaceVideos([]);
          setWorkspaceCurrentIndex(-1);
        }
        if (workspaceOutputOwnerRef.current !== workspaceRoot) {
          workspaceOutputOwnerRef.current = workspaceRoot;
          setWorkspaceOutputRoot(info.imagePool || "");
        }
        const loaded = await loadWorkspaceVideos({ replace: workspaceChanged, silent: true });
        if (cancelled) return;
        setStatus(`Workspace: ${info.name || info.root} · ${loaded.length} video(s)`);
      } catch (err) {
        if (!cancelled) showError(err);
      } finally {
        if (!cancelled) onReady?.();
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [mode, workspaceRoot, onReady, showError, loadWorkspaceVideos]);

  useEffect(() => {
    if (mode !== "workspace" || !workspaceRoot.trim()) return;
    const onMediaChanged = (event: Event) => {
      if (!isWorkspaceMediaChangedEvent(event)) return;
      if (!isSameWorkspaceRoot(event.detail.workspaceRoot, workspaceRoot)) return;
      void loadWorkspaceVideos({ silent: true });
    };
    window.addEventListener(WORKSPACE_MEDIA_CHANGED_EVENT, onMediaChanged);
    return () => window.removeEventListener(WORKSPACE_MEDIA_CHANGED_EVENT, onMediaChanged);
  }, [loadWorkspaceVideos, mode, workspaceRoot]);

  // Load segment manifest when the selected video changes
  useEffect(() => {
    if (mode !== "workspace" || !current?.path || !workspaceRoot.trim()) {
      setLoadedManifest(null);
      return;
    }
    let cancelled = false;
    const durationMs = secondsToMs(current.duration);
    loadVideoSegmentManifest(workspaceRoot, current.path, durationMs)
      .then((m) => {
        if (cancelled) return;
        setLoadedManifest(m);
        setManifestOwner(workspaceRoot);
      })
      .catch((err) => {
        if (!cancelled) showError(err);
      });
    return () => {
      cancelled = true;
    };
  }, [mode, current?.path, current?.duration, workspaceRoot, showError]);

  useEffect(() => {
    const path = current?.path;
    if (!active || !path || debouncedScrubTime !== scrubTime) return;
    let disposed = false;
    getVideoFrameBase64(path, scrubTime, "jpg", PREVIEW_MAX_EDGE)
      .then((data) => {
        if (!disposed) setPreviewFrame({ path, time: scrubTime, data, error: data ? "" : "Frame unavailable." });
      })
      .catch((error) => {
        if (!disposed) setPreviewFrame({ path, time: scrubTime, data: "", error: errMessage(error) });
      });
    return () => { disposed = true; };
  }, [active, current?.path, debouncedScrubTime, scrubTime, previewAttempt]);

  const updateCaptureJobState = useCallback((next: CaptureJob) => {
    setJob(next);
    const processed = next.processed ?? next.saved ?? 0;
    const errors = next.errors ?? [];
    const result = next.status === "done" ? (errors.length ? "导出完成，部分帧出错" : "导出完成") :
      next.status === "cancelled" ? "已停止" : next.status === "error" ? "导出失败" : "正在导出";
    const counts = `已保存 ${next.saved ?? 0} 帧 · 已跳过 ${next.skipped ?? 0} 帧`;
    const detail = next.status === "running" && stoppingRef.current ? "正在停止…" : next.detail;
    setStatus(`${result} · ${counts}${errors.length ? ` · ${errors.length} 处错误` : ""}`);
    setLog([`已处理 ${processed} / ${next.total || processed} 帧。`, detail,
      ...errors.slice(0, 20), errors.length > 20 ? `另有 ${errors.length - 20} 处错误。` : ""].filter(Boolean).join("\n"));
    if (next.status === "running") return;
    stoppingRef.current = false;
    setStopping(false);
    showToast(`${result}。 ${counts}。`, {
      variant: errors.length || next.status === "error" ? "error" : next.status === "cancelled" ? "info" : "success",
      explorerPath: jobOutputPathRef.current
    });
  }, [showToast]);

  const jobId = job?.id;
  useEffect(() => {
    if (!running || !jobId) return;
    let disposed = false;
    let timer: number;
    async function poll(id: string) {
      try {
        const next = await getCaptureJob(id);
        if (disposed) return;
        updateCaptureJobState(next);
        if (next.status !== "running") return;
      } catch (error) {
        if (!disposed) setStatus(`正在重试读取进度… ${errMessage(error)}`);
      }
      if (!disposed) timer = window.setTimeout(() => void poll(id), 500);
    }
    timer = window.setTimeout(() => void poll(jobId), 500);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [jobId, running, updateCaptureJobState]);

  // ---------------------------------------------------------------------------
  // Video list handlers
  // ---------------------------------------------------------------------------

  function changeMode(nextMode: VideoMode, nextTab: PageTab = "export") {
    if (busy || nextMode === mode) return;
    setMode(nextMode);
    setPageTab(nextTab);
    setScrubTime(0);
    setPreviewFrame(null);
    setLoadedManifest(null);
    setJob(null);
    setLog("就绪。");
    setLogPath(undefined);
    jobOutputPathRef.current = undefined;
    setStatus(
      nextMode === "quick"
        ? "Quick Export: add videos and choose an output folder."
        : workspaceRoot.trim()
          ? "Loading workspace videos..."
          : "Workspace Project: open a workspace to load its media."
    );
  }

  function openTab(tab: PageTab) {
    if (tab === "segments" && mode === "quick") {
      changeMode("workspace", tab);
    } else {
      setPageTab(tab);
    }
  }

  function selectVideo(index: number) {
    const video = videos[index];
    if (!video) return;
    setCurrentIndex(index);
    setScrubTime(0);
  }

  function removeVideo(index: number) {
    if (index === currentIndex) setScrubTime(0);
    setVideos((items) => {
      const next = items.filter((_, i) => i !== index);
      setCurrentIndex((cur) => {
        if (next.length === 0) return -1;
        if (cur === index) return Math.min(index, next.length - 1);
        if (cur > index) return cur - 1;
        return cur;
      });
      return next;
    });
  }

  function updateCaptureSegment(segmentIndex: number, patch: Partial<CaptureSegment>) {
    setVideos((items) =>
      items.map((video, videoIndex) => {
        if (videoIndex !== currentIndex) return video;
        return {
          ...video,
          segments: video.segments.map((segment, index) => {
            if (index !== segmentIndex) return segment;
            return updateVideoCaptureSegment(segment, patch, video.duration);
          })
        };
      })
    );
  }

  async function addVideos() {
    try {
      const selected = (await chooseVideoFiles()).filter((item) => item.ok !== false).map(normalizeVideo);
      if (!selected.length) return;
      setVideos((items) => {
        const keys = new Set(items.map((item) => item.path));
        const added = selected.filter((item) => !keys.has(item.path));
        return [...items, ...added];
      });
      setCurrentIndex((index) => (index >= 0 ? index : 0));
      setScrubTime(0);
      setStatus(`Added ${selected.length} video(s).`);
    } catch (err) {
      showError(err);
    }
  }

  async function chooseOutput() {
    try {
      const path = await chooseVideoOutputFolder();
      if (path) setOutputRoot(path);
    } catch (err) {
      showError(err);
    }
  }

  async function openOutput() {
    if (!outputRoot) return;
    try {
      const opened = await openVideoOutputFolder(outputRoot);
      if (!opened) showToast("无法打开输出文件夹。", { variant: "error" });
    } catch (err) {
      showError(err);
    }
  }

  // ---------------------------------------------------------------------------
  // Segments tab handlers
  // ---------------------------------------------------------------------------

  function handleAddSegment() {
    if (!current || !manifest) return;
    const durationMs = secondsToMs(current.duration);
    const startMs = secondsToMs(clamp(scrubTime, 0, current.duration));
    const endMs = secondsToMs(clamp(scrubTime + Math.min(5, current.duration || 5), 0, current.duration));
    const seg = createVideoSegment(current.path, startMs, endMs, durationMs);
    setLoadedManifest((prev) => {
      if (!prev) return prev;
      return { ...prev, segments: [...prev.segments, seg], updatedAt: new Date().toISOString() };
    });
  }

  function handleUpdateSegment(
    id: string,
    patch: Partial<Pick<ManifestSegment, "startMs" | "endMs" | "label" | "enabled">>
  ) {
    if (!current) return;
    const durationMs = secondsToMs(current.duration);
    setLoadedManifest((prev) => {
      if (!prev) return prev;
      const segments = prev.segments.map((seg) => {
        if (seg.id !== id) return seg;
        const next = { ...seg, ...patch, updatedAt: new Date().toISOString() };
        next.startMs = clamp(next.startMs, 0, durationMs);
        next.endMs = clamp(next.endMs, next.startMs, durationMs);
        return next;
      });
      return { ...prev, segments, updatedAt: new Date().toISOString() };
    });
  }

  function handleRemoveSegment(id: string) {
    setLoadedManifest((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        segments: prev.segments.filter((seg) => seg.id !== id),
        updatedAt: new Date().toISOString()
      };
    });
  }

  async function handleSaveSegments() {
    if (mode !== "workspace" || !manifest || !workspaceRoot.trim()) return;
    setSaving(true);
    try {
      await saveVideoSegmentManifest(workspaceRoot, manifest);
      setSavedSegmentPath(segmentPath);
      showToast("Segments saved.", { explorerPath: segmentPath });
    } catch (err) {
      showError(err);
    } finally {
      setSaving(false);
    }
  }
  // ---------------------------------------------------------------------------
  // Export tab handlers
  // ---------------------------------------------------------------------------

  async function captureCurrentFrame() {
    if (running || captureActionRef.current) return;
    if (!current || !outputRoot) {
      showToast("Choose a video and output folder first.", { variant: "error" });
      return;
    }
    captureActionRef.current = true;
    setCaptureAction("frame");
    try {
      const written = await saveVideoFrame(
        current.path,
        outputRoot,
        scrubTime,
        prefix.trim(),
        format
      );
      const path = workspaceAbsolute(workspaceRoot, written);
      setLog(`已保存 ${written}`);
      setLogPath(path);
      setStatus(`已保存 ${formatClock(scrubTime)} 处的帧。`);
      showToast(`已保存 ${formatClock(scrubTime)} 处的帧。`, { explorerPath: path });
    } catch (err) {
      showError(err);
    } finally {
      captureActionRef.current = false;
      setCaptureAction(null);
    }
  }

  async function exportVideos(scope: "current" | "all") {
    if (running || captureActionRef.current) return;
    const selectedVideos = (scope === "current" ? (current ? [current] : []) : videos)
      .filter((item) => frameCount(item.segments) > 0);
    if (!selectedVideos.length || !outputRoot) {
      showToast("Choose videos and output folder first.", { variant: "error" });
      return;
    }
    const total = selectedVideos.reduce((sum, v) => sum + frameCount(v.segments), 0);
    if (!total) {
      showToast("No frames to export. Add segments and intervals first.", { variant: "error" });
      return;
    }
    await runWithConfirm(
      {
        title: "导出视频帧",
        message: `从 ${selectedVideos.length} 个视频处理 ${total} 帧${deduplicateSimilar ? `，并跳过相似度至少为 ${similarityPercent}% 的帧` : ""}？`,
        confirmLabel: "导出"
      },
      async () => {
        if (captureActionRef.current) return;
        captureActionRef.current = true;
        setCaptureAction("export");
        try {
          const next = await startCaptureJobs({
            jobs: selectedVideos.map((v) => ({
              path: v.path,
              prefix: prefix.trim(),
              segments: v.segments
            })),
            outputRoot,
            prefix: prefix.trim(),
            format,
            total,
            deduplicateSimilar,
            similarityThreshold: similarityPercent / 100
          });
          const path = workspaceAbsolute(workspaceRoot, outputRoot);
          jobOutputPathRef.current = path;
          setLogPath(path);
          updateCaptureJobState(next);
        } catch (err) {
          showError(err);
        } finally {
          captureActionRef.current = false;
          setCaptureAction(null);
        }
      }
    );
  }

  async function cancelJob() {
    if (!job?.id || !running || stoppingRef.current) return;
    stoppingRef.current = true;
    setStopping(true);
    try {
      await cancelCaptureJob(job.id);
    } catch (err) {
      stoppingRef.current = false;
      setStopping(false);
      showError(err);
    }
  }

  // ---------------------------------------------------------------------------
  // Render
  // ---------------------------------------------------------------------------

  const jobHasErrors = Boolean(job?.errors?.length || job?.status === "error");
  const isExportTab = pageTab === "export";
  const videoMeta = current
    ? `${current.width}x${current.height} | ${formatClock(current.duration)}`
    : "No video loaded";

  return (
    <main className="video-workspace">
      <section className="panel video-preview-panel">
        <div className="panel-header">
          <span>{isExportTab ? "Video" : "Video Segments"}</span>
          <span className="status">{videoMeta}</span>
        </div>
        {isExportTab ? (
          <ExportStage
            current={current}
            scrubTime={scrubTime}
            setScrubTime={setScrubTime}
            setIsScrubbing={setIsScrubbing}
            preview={preview}
            busy={busy}
            readySegmentCount={manifest?.segments.filter((segment) => segment.enabled).length ?? 0}
            onUseWorkspaceSegments={() => {
              if (!manifest || !current || busy) return;
              const segments = captureSegmentsFromManifest(
                manifest.segments, current.duration, current.segments[0]?.interval ?? 1
              );
              if (!segments.length) return;
              setVideos((items) => items.map((item) => item.path === current.path ? { ...item, segments } : item));
            }}
            onUpdateCaptureSegment={updateCaptureSegment}
          />
        ) : (
          <SegmentsTab
            current={current}
            scrubTime={scrubTime}
            setScrubTime={setScrubTime}
            setIsScrubbing={setIsScrubbing}
            preview={preview}
            manifest={manifest}
            saving={saving}
            onAddSegment={handleAddSegment}
            onUpdateSegment={handleUpdateSegment}
            onRemoveSegment={handleRemoveSegment}
            onSetCurrentTime={setScrubTime}
          />
        )}
      </section>

      <aside className="panel sb-inspector video-inspector" aria-label="视频导出与片段">
        <div className="sb-inspector__tabs" role="group" aria-label="视频工具">
          <button type="button" aria-pressed={isExportTab} onClick={() => openTab("export")}>
            <IconDownload /> 导出帧
          </button>
          <button type="button" aria-pressed={!isExportTab} onClick={() => openTab("segments")} disabled={busy}>
            <IconVideo /> 片段
          </button>
        </div>
        <div className="sb-inspector__body video-inspector__body">
          <VideoSourceList
            workspaceRoot={workspaceRoot}
            mode={mode}
            busy={busy || saving}
            videos={videos}
            currentIndex={currentIndex}
            onModeChange={changeMode}
            onAdd={() => void addVideos()}
            onChooseWorkspace={() => chooseWorkspaceFolder().catch(showError)}
            onSelect={selectVideo}
            onRemove={removeVideo}
          />
          {isExportTab ? (
            <>
              <section className="video-inspector__section" aria-labelledby="video-output-heading">
                <h2 id="video-output-heading">输出设置</h2>
                <div className="video-inspector__folder">
                  {outputRoot ? (
                    <button
                      type="button"
                      className="video-inspector__path"
                      title={outputRoot}
                      data-explorer-path={workspaceAbsolute(workspaceRoot, outputRoot)}
                      aria-label={`打开输出文件夹 ${outputRoot}`}
                      onClick={() => void openOutput()}
                    >
                      <IconFolder />
                      <span className="video-inspector__ellipsis video-inspector__path-text">
                        <bdi dir="ltr">{outputRoot}</bdi>
                      </span>
                    </button>
                  ) : (
                    <span className="video-inspector__path"><IconFolder /> 选择输出文件夹</span>
                  )}
                  <button type="button" onClick={() => void chooseOutput()} disabled={busy}>浏览…</button>
                </div>
                <div className="video-inspector__settings">
                  <label className="video-inspector__field">
                    文件名前缀
                    <input
                      value={prefix}
                      onChange={(event) => setPrefix(event.target.value)}
                      disabled={busy}
                      placeholder="源视频名称"
                    />
                  </label>
                  <div className="video-inspector__choice" role="group" aria-label="输出格式">
                    {(["png", "jpg"] as const).map((choice) => (
                      <button
                        type="button"
                        key={choice}
                        aria-pressed={format === choice}
                        onClick={() => setFormat(choice)}
                        disabled={busy}
                      >
                        {choice.toUpperCase()}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="video-inspector__settings">
                  <label className="video-inspector__field">
                    相似帧去重
                    <input
                      className="video-inspector__switch"
                      type="checkbox"
                      role="switch"
                      checked={deduplicateSimilar}
                      onChange={(event) => setDeduplicateSimilar(event.target.checked)}
                      disabled={busy}
                    />
                  </label>
                  <div className="video-inspector__percent">
                    <CommittedNumberInput
                      label="相似度阈值（百分比）"
                      min={80}
                      max={100}
                      step={0.5}
                      value={similarityPercent}
                      disabled={busy || !deduplicateSimilar}
                      onCommit={setSimilarityPercent}
                    />
                    <span aria-hidden="true">%</span>
                  </div>
                </div>
              </section>
              <section className="video-inspector__section" aria-labelledby="video-estimate-heading">
                <div className="video-inspector__heading">
                  <h2 id="video-estimate-heading">预计帧数</h2>
                  <div className="video-inspector__estimate">
                    <span><strong>{currentFrames.toLocaleString()}</strong> 当前</span>
                    <span aria-hidden="true">/</span>
                    <span><strong>{totalFrames.toLocaleString()}</strong> 全部</span>
                  </div>
                </div>
                <button
                  type="button"
                  className="video-inspector__capture"
                  onClick={() => void captureCurrentFrame()}
                  disabled={!current || !outputRoot || busy}
                >
                  <IconBox /> {captureAction === "frame" ? "正在保存…" : "截取当前帧"}
                </button>
              </section>
              {running ? (
                <JobStatusPanel
                  className="video-inspector__progress"
                  running
                  done={job?.processed ?? job?.saved ?? 0}
                  total={job?.total || totalFrames || 1}
                  detail={stopping ? "正在停止…" : status}
                />
              ) : null}
              <details className="video-inspector__log" data-explorer-path={logPath}>
                <summary>
                  <IconChevronRight size={14} /> 任务日志
                  {job && !running && jobHasErrors ? (
                    <IconAlert className="video-inspector__warning" role="img" aria-hidden={false} aria-label="导出有错误" />
                  ) : job?.status === "done" ? (
                    <span className="video-inspector__done" role="img" aria-label="导出完成"><IconCheck size={12} /></span>
                  ) : null}
                </summary>
                {job && !running ? <p className="video-inspector__hint">{status}</p> : null}
                <LogPanel>{log}</LogPanel>
              </details>
            </>
          ) : (
            <section className="video-inspector__section" data-explorer-path={savedSegmentPath === segmentPath ? segmentPath : undefined}>
              <h2>工作区片段</h2>
              <p className="video-inspector__hint">
                {manifest ? `已定义 ${manifest.segments.length} 个片段` :
                  workspaceRoot.trim() ? "选择一个视频以编辑片段。" : "打开工作区后可编辑片段。"}
              </p>
            </section>
          )}
        </div>
        <div className="sb-inspector__footer video-inspector__footer">
          {!isExportTab ? (
            <button type="button" className="ui-btn--solid" onClick={() => void handleSaveSegments()} disabled={!manifest || saving}>
              {saving ? "正在保存…" : "保存片段"}
            </button>
          ) : running ? (
            <button type="button" className="danger" onClick={() => void cancelJob()} disabled={stopping}>
              {stopping ? "正在停止…" : "停止导出"}
            </button>
          ) : (
            <>
              <button type="button" onClick={() => void exportVideos("current")} disabled={!currentFrames || !outputRoot || busy}>
                导出当前片段
              </button>
              <button
                type="button"
                className="ui-btn--solid"
                onClick={() => void exportVideos("all")}
                disabled={!totalFrames || !outputRoot || busy}
              >
                {captureAction === "export" ? "正在启动…" : "全部导出"}
              </button>
            </>
          )}
        </div>
      </aside>
    </main>
  );
}
