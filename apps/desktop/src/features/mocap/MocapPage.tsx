import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { workspaceAbsolute, WORKSPACE_PATHS } from "../../workspace/layout";
import { useToast } from "../../components/useToast";
import { IconRefresh } from "../../ui/icons";
import {
  mocapApi,
  type EditReply,
  type EngineStatus,
  type PoseData,
  type PoseVariant,
  type Take,
  type TakeIssue,
  type TakeView
} from "./mocapApi";
import {
  applyDelta,
  frameAtTime,
  lowConfidenceFrames,
  reviewFrames,
  stepReviewFrame,
  referenceFrameForViewTime,
  statusLabel,
  viewFrameAt,
  viewTimeAt
} from "./mocapDomain";
import { BlenderFramesPanel, JointRepairPanel, KeyframePanel } from "./MocapEditPanels";
import { addDrag, deleteKeyframe, keyframes, marksFor, rangesFor, type CurvePreset } from "./mocapEdits";
import { CapturePanel, EnvironmentPanel, ExportPanel, IssuesPanel, TakeList } from "./MocapPanels";
import { MocapStage } from "./MocapStage";
import { MocapTimeline, type FrameRange } from "./MocapTimeline";
import { MultiviewOverview, type OverviewTile } from "./MultiviewOverview";
import { NewTakeDialog } from "./NewTakeDialog";
import { SkeletonView } from "./SkeletonView";
import { useMocapEditor } from "./useMocapEditor";
import "./mocap.css";

type Props = { active: boolean; workspaceRoot: string; onReady?: () => void };

const POLL_MS = 1000;

/**
 * Motion capture: AniMocap captures of workspace videos. The engine computes everything;
 * this page shows the take (video + 2D joints, 3D view, timeline, issues), edits
 * it (drag keyframes, per-joint repair) and exports it. Every edit is applied by
 * the engine and saved at once; undo/redo walks the saved edit sessions.
 */
export function MocapPage(props: Props) {
  return <WorkspaceMocapPage key={props.workspaceRoot} {...props} />;
}

function WorkspaceMocapPage({ active, workspaceRoot, onReady }: Props) {
  const { showToast } = useToast();
  const [status, setStatus] = useState<EngineStatus | null>(null);
  const [takes, setTakes] = useState<Take[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loadedPose, setPose] = useState<PoseData | null>(null);
  const [poseOwner, setPoseOwner] = useState("");
  const [poseError, setPoseError] = useState("");
  const [poseAttempt, setPoseAttempt] = useState(0);
  const [comparisonVariant, setComparisonVariant] = useState<PoseVariant | null>(null);
  const [comparison, setComparison] = useState<PoseData | null>(null);
  const [issues, setIssues] = useState<TakeIssue[]>([]);
  const [frame, setFrame] = useState(0);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [range, setRange] = useState<FrameRange>(null);
  const [loop, setLoop] = useState(false);
  const [showLabels, setShowLabels] = useState(false);
  const [selectedJoint, setSelectedJoint] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [captureActions, setCaptureActions] = useState<string[]>([]);
  const captureActionsRef = useRef(new Set<string>());
  const [editMode, setEditMode] = useState(false);
  const [curve, setCurve] = useState<CurvePreset>("smooth");
  const [exportFrames, setExportFrames] = useState<number[]>([]);
  const [exporting, setExporting] = useState(false);
  const [blenderOutput, setBlenderOutput] = useState<{ takeId: string; path: string } | null>(null);
  // Multiview review: the views, the one shown (null = fused pose on the reference view), the overview grid.
  const [views, setViews] = useState<TakeView[]>([]);
  const [activeView, setActiveView] = useState<string | null>(null);
  const [overview, setOverview] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const frameRef = useRef(0);

  useEffect(() => onReady?.(), [onReady]);

  const take = takes.find((item) => item.id === selectedId) ?? null;
  const capturing = take?.capture.status === "capturing" || take?.capture.status === "cancelling";
  const view = views.find((item) => item.id === activeView) ?? null;
  // Other views are reviewed read-only; edits apply to the fused pose (Studio rule).
  const dragAllowed = !view;

  const onApplied = useCallback((reply: EditReply) => {
    setPose((current) => (current ? applyDelta(current, reply.pose, reply.inferred) : current));
    setComparison((current) =>
      current?.variant === "baseline" ? applyDelta(current, reply.baseline) : current
    );
  }, []);
  const onEditError = useCallback((message: string) => showToast(message, { variant: "error" }), [showToast]);
  const editor = useMocapEditor({
    workspaceRoot,
    takeId: take?.hasMotion ? take.id : null,
    enabled: !!take?.hasMotion,
    onApplied,
    onError: onEditError
  });

  const refreshStatus = useCallback(
    async (deep = false) => {
      try {
        setStatus(deep ? await mocapApi.refreshStatus() : await mocapApi.status());
      } catch (error) {
        showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
      }
    },
    [showToast]
  );

  const refreshTakes = useCallback(async () => {
    if (!workspaceRoot) return;
    try {
      const list = await mocapApi.takes(workspaceRoot);
      setTakes(list);
      setSelectedId((current) =>
        current && list.some((item) => item.id === current) ? current : (list[0]?.id ?? null)
      );
    } catch (error) {
      showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
    }
  }, [workspaceRoot, showToast]);

  useEffect(() => {
    if (!active) return;
    void refreshStatus();
    void refreshTakes();
  }, [active, refreshStatus, refreshTakes]);

  const runningTakeIds = JSON.stringify(
    takes.filter((item) => ["capturing", "cancelling"].includes(item.capture.status)).map((item) => item.id)
  );
  useEffect(() => {
    const ids: string[] = JSON.parse(runningTakeIds);
    if (!active || !ids.length) return;
    let disposed = false;
    let timer: number;
    async function poll() {
      const results = await Promise.allSettled(ids.map((id) => mocapApi.take(workspaceRoot, id)));
      if (disposed) return;
      const updates = new Map(
        results.flatMap((result) => result.status === "fulfilled" ? [[result.value.id, result.value] as const] : [])
      );
      if (updates.size) {
        setTakes((list) => list.map((item) => {
          const next = updates.get(item.id);
          const status = item.capture.status;
          if (!next || (status !== "capturing" && status !== "cancelling")) return item;
          if (status === "cancelling" && next.capture.status === "capturing") return item;
          return next;
        }));
      }
      timer = window.setTimeout(() => void poll(), POLL_MS);
    }
    timer = window.setTimeout(() => void poll(), POLL_MS);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [active, runningTakeIds, workspaceRoot]);

  useEffect(() => {
    if (!active) videoRef.current?.pause();
  }, [active]);

  const poseKey = take?.hasMotion && !capturing ? `${take.id}|${take.edits?.updatedAt ?? ""}` : "";
  const pose = poseOwner === poseKey ? loadedPose : null;
  useEffect(() => {
    setPose(null);
    setPoseError("");
    setIssues([]);
    setViews([]);
    setSelectedJoint(null);
    if (!poseKey || !take) return;
    let cancelled = false;
    mocapApi
      .pose(workspaceRoot, take.id)
      .then((data) => {
        if (cancelled) return;
        setPoseOwner(poseKey);
        setPose(data);
      })
      .catch((error) => {
        if (!cancelled) setPoseError(error instanceof Error ? error.message : String(error));
      });
    mocapApi
      .issues(workspaceRoot, take.id)
      .then((list) => !cancelled && setIssues(list))
      .catch(() => undefined);
    if (take.mode === "multiview") {
      mocapApi
        .views(workspaceRoot, take.id)
        .then((list) => !cancelled && setViews(list))
        .catch(() => undefined);
    }
    return () => {
      cancelled = true;
    };
    // take is read through poseKey; refetch only when the take or its edits change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [poseKey, poseAttempt, workspaceRoot]);

  useEffect(() => {
    setComparison(null);
    if (!poseKey || !take || !comparisonVariant) return;
    let cancelled = false;
    mocapApi
      .pose(workspaceRoot, take.id, comparisonVariant)
      .then((data) => !cancelled && setComparison(data))
      .catch((error) => {
        if (!cancelled) showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [poseKey, comparisonVariant, workspaceRoot, showToast]);

  useEffect(() => {
    videoRef.current?.pause();
    setPlaying(false);
    setFrame(0);
    setTime(0);
    setRange(null);
    setLoop(false);
    setEditMode(false);
    setExportFrames([]);
    setActiveView(null);
    setOverview(false);
  }, [selectedId]);

  const frameCount = pose?.times.length ?? 0;

  frameRef.current = frame;
  // The video shown plays on its own clock; the timeline is always the reference's.
  const videoTimeAt = useCallback(
    (reference: number) => (view ? viewTimeAt(view, reference) : (pose?.times[reference] ?? 0)),
    [view, pose]
  );

  const seek = useCallback(
    (target: number) => {
      if (!pose || !frameCount) return;
      const next = Math.min(Math.max(Math.round(target), 0), frameCount - 1);
      setFrame(next);
      setTime(pose.times[next]);
      const element = videoRef.current;
      if (element) element.currentTime = videoTimeAt(next);
    },
    [pose, frameCount, videoTimeAt]
  );

  const onVideoTime = useCallback(
    (seconds: number) => {
      if (!pose) return;
      let next = view
        ? referenceFrameForViewTime(view, seconds, pose.times.length)
        : frameAtTime(pose.times, seconds);
      if (loop && range && videoRef.current && !videoRef.current.paused && (next > range.last || next < range.first)) {
        next = range.first;
        if (videoRef.current) videoRef.current.currentTime = videoTimeAt(next);
      }
      setFrame(next);
      setTime(pose.times[next] ?? seconds);
    },
    [pose, loop, range, view, videoTimeAt]
  );

  const togglePlay = useCallback(() => {
    const element = videoRef.current;
    if (!element) return;
    if (element.paused) {
      if (loop && range && (frame < range.first || frame >= range.last)) seek(range.first);
      void element.play().catch((error) => {
        if (!(error instanceof DOMException && error.name === "AbortError")) {
          showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
        }
      });
    } else element.pause();
  }, [loop, range, frame, seek, showToast]);

  const toggleExportFrame = useCallback((target: number) => {
    setExportFrames((current) =>
      current.includes(target)
        ? current.filter((value) => value !== target)
        : [...current, target].sort((a, b) => a - b)
    );
  }, []);

  const setRangeStart = useCallback(
    () => setRange((current) => ({ first: frame, last: Math.max(frame, current?.last ?? frameCount - 1) })),
    [frame, frameCount]
  );
  const setRangeEnd = useCallback(
    () => setRange((current) => ({ first: Math.min(frame, current?.first ?? 0), last: frame })),
    [frame]
  );

  const lowConfidence = useMemo(() => (pose ? lowConfidenceFrames(pose) : []), [pose]);
  const flaggedFrames = useMemo(
    () => reviewFrames(frameCount, issues.map((issue) => issue.frame), lowConfidence, pose?.inferred.map(([f]) => f) ?? []),
    [frameCount, issues, lowConfidence, pose]
  );
  const previousFlagged = stepReviewFrame(flaggedFrames, frame, -1);
  const nextFlagged = stepReviewFrame(flaggedFrames, frame, 1);

  // Studio shortcuts: Space, ←/→, Shift+←/→, I/O, L.
  useEffect(() => {
    if (!active || !pose) return;
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      if (target && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)))
        return;
      const key = event.key.toLowerCase();
      if (event.ctrlKey || event.metaKey) {
        if (!dragAllowed) return;
        if (key === "z" && !event.shiftKey) editor.undo();
        else if (key === "y" || (key === "z" && event.shiftKey)) editor.redo();
        else return;
        event.preventDefault();
        return;
      }
      if (event.altKey) {
        const targetFrame = key === "arrowleft" ? previousFlagged : key === "arrowright" ? nextFlagged : null;
        if (targetFrame !== null) {
          event.preventDefault();
          seek(targetFrame);
        }
        return;
      }
      if (key === " " && target?.closest("button, [role=button], a")) return;
      if (key === " ") togglePlay();
      else if (key === "delete" && dragAllowed) editor.change((current) => deleteKeyframe(current, frame));
      else if (key === "b") toggleExportFrame(frame);
      else if (key === "arrowleft") seek(frame - (event.shiftKey ? 10 : 1));
      else if (key === "arrowright") seek(frame + (event.shiftKey ? 10 : 1));
      else if (key === "i") setRangeStart();
      else if (key === "o") setRangeEnd();
      else if (key === "l" && range) setLoop((value) => !value);
      else return;
      event.preventDefault();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, pose, frame, range, seek, togglePlay, setRangeStart, setRangeEnd, editor, toggleExportFrame,
    previousFlagged, nextFlagged, dragAllowed]);
  const marks = useMemo(
    () => ({
      issues: [...new Set(issues.map((issue) => issue.frame))],
      inferred: pose ? [...new Set(pose.inferred.map(([inferredFrame]) => inferredFrame))] : [],
      lowConfidence,
      keyframes: keyframes(editor.edits),
      ...(selectedJoint !== null ? jointMarks(selectedJoint) : {}),
      exportFrames
    }),
    // jointMarks reads editor.edits, listed here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [issues, pose, lowConfidence, editor.edits, selectedJoint, exportFrames]
  );

  function jointMarks(joint: number) {
    const marks = marksFor(editor.edits, joint);
    const of = (trust: string) => marks.filter((mark) => mark.trust === trust).map((mark) => mark.frame);
    return {
      locked: of("locked"),
      weighted: of("weighted"),
      excluded: of("excluded"),
      ranges: rangesFor(editor.edits, joint).map(([first, last]) => [first, last] as [number, number])
    };
  }

  async function exportBlender() {
    if (!take) return;
    setExporting(true);
    try {
      const result = await mocapApi.export(workspaceRoot, take.id, {
        format: "blender",
        frames: exportFrames
      });
      const path = workspaceAbsolute(workspaceRoot, result.path);
      setBlenderOutput({ takeId: take.id, path });
      showToast(`Exported ${result.relativePath}`, { variant: "success", explorerPath: path });
    } catch (error) {
      showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
    } finally {
      setExporting(false);
    }
  }

  // A fused multiview pose is drawn over the reference (most frontal) view.
  const referenceVideo = useMemo(() => {
    if (!take) return "";
    const sorted = [...take.sources].sort((a, b) => Math.abs(a.yaw ?? 0) - Math.abs(b.yaw ?? 0));
    return sorted[0]?.video ?? "";
  }, [take]);

  const stagePose = view ? view.pose : pose;
  const stageFrame = view ? Math.round(viewFrameAt(view, frame)) : frame;

  const overviewTiles: OverviewTile[] = useMemo(() => {
    if (!pose || !overview) return [];
    const fused: OverviewTile = {
      id: null,
      label: "Fused",
      video: referenceVideo,
      pose,
      frame,
      time: pose.times[frame] ?? 0
    };
    return [
      fused,
      ...views.map((item) => ({
        id: item.id,
        label: `${item.id}${item.yaw != null ? ` · ${item.yaw}°` : ""}`,
        video: item.video,
        pose: item.pose,
        frame: Math.round(viewFrameAt(item, frame)),
        time: viewTimeAt(item, frame)
      }))
    ];
  }, [pose, overview, views, frame, referenceVideo]);

  async function runCaptureAction(id: string, request: () => Promise<Take>) {
    const pending = captureActionsRef.current;
    if (pending.has(id)) return;
    pending.add(id);
    setCaptureActions([...pending]);
    try {
      const next = await request();
      setTakes((list) => list.map((item) => (item.id === next.id ? next : item)));
    } catch (error) {
      showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
    } finally {
      pending.delete(id);
      setCaptureActions([...pending]);
    }
  }

  if (!workspaceRoot) {
    return <div className="mc-page mc-page--empty">Open a workspace to use motion capture</div>;
  }

  return (
    <div className="mc-page">
      <header className="mc-head">
        <h1 className="mc-title">Motion capture</h1>
        {take ? (
          <span className="mc-muted" data-explorer-path={workspaceAbsolute(workspaceRoot, `${WORKSPACE_PATHS.mocap}/${take.id}`)}>
            {take.name} · {statusLabel(take)}
          </span>
        ) : null}
        <span className="mc-spacer" />
        <button
          type="button"
          className="ui-btn--ghost ui-btn--icon ui-btn--sm"
          onClick={() => void refreshTakes()}
          title="Refresh"
          aria-label="Refresh"
        >
          <IconRefresh size={14} />
        </button>
        <button
          type="button"
          className="mc-primary"
          onClick={() => setCreating(true)}
          disabled={!status?.engine.built}
        >
          New capture
        </button>
      </header>
      <aside className="mc-left">
        <TakeList workspaceRoot={workspaceRoot} takes={takes} selectedId={selectedId} onSelect={setSelectedId} />
        <section className="mc-section">
          <h2 className="ui-eyebrow">This computer</h2>
          <EnvironmentPanel status={status} onRefresh={refreshStatus} />
        </section>
      </aside>
      <main className="mc-center">
        {take && poseKey && !pose ? (
          <div className="mc-empty" role={poseError ? "alert" : "status"}>
            {poseError || "Loading motion…"}
            {poseError ? <button type="button" onClick={() => setPoseAttempt((value) => value + 1)}>Retry</button> : null}
          </div>
        ) : take && poseKey ? (
          <>
            <div className="mc-stage-tools">
              <label className="mc-check">
                <input
                  type="checkbox"
                  checked={showLabels}
                  onChange={(event) => setShowLabels(event.target.checked)}
                />
                Joint names
              </label>
              <label className="mc-check">
                Overlay
                <select
                  value={comparisonVariant ?? ""}
                  onChange={(event) =>
                    setComparisonVariant((event.target.value || null) as PoseVariant | null)
                  }
                >
                  <option value="">None</option>
                  <option value="baseline">Before reconstruction</option>
                  <option value="refined">Captured (unedited)</option>
                </select>
              </label>
              {take.mode === "multiview" ? (
                <>
                  <label className="mc-check">
                    View
                    <select
                      value={activeView ?? ""}
                      onChange={(event) => {
                        setActiveView(event.target.value || null);
                        setOverview(false);
                      }}
                    >
                      <option value="">Fused (editable)</option>
                      {views.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.id}
                          {item.yaw != null ? ` · ${item.yaw}°` : ""} (read-only)
                        </option>
                      ))}
                    </select>
                  </label>
                  <button
                    type="button"
                    className={`ui-btn--sm${overview ? " is-active" : ""}`}
                    aria-pressed={overview}
                    disabled={!views.length}
                    onClick={() => {
                      videoRef.current?.pause();
                      setOverview((value) => !value);
                    }}
                  >
                    Overview
                  </button>
                </>
              ) : null}
            </div>
            {overview ? (
              <MultiviewOverview
                workspaceRoot={workspaceRoot}
                tiles={overviewTiles}
                onOpen={(id) => {
                  setActiveView(id);
                  setOverview(false);
                }}
              />
            ) : (
              <MocapStage
                key={view ? `${take.id}:view:${view.id}` : `${take.id}:fused`}
                workspaceRoot={workspaceRoot}
                video={view ? view.video : referenceVideo}
                videoRef={videoRef}
                pose={stagePose}
                comparison={view ? null : comparison}
                frame={stageFrame}
                showLabels={showLabels}
                selectedJoint={selectedJoint}
                onSelectJoint={setSelectedJoint}
                onTime={onVideoTime}
                onPlayingChange={setPlaying}
                onLoaded={() => seek(frameRef.current)}
                editMode={editMode && dragAllowed && editor.loaded}
                onDragJoint={(joint, dragPx) =>
                  editor.change((current) => addDrag(current, joint, frame, dragPx, curve))
                }
              />
            )}
            <MocapTimeline
              frame={frame}
              frameCount={frameCount}
              fps={pose?.fps ?? 30}
              time={time}
              playing={playing}
              range={range}
              loop={loop}
              marks={marks}
              previousFlagged={previousFlagged}
              nextFlagged={nextFlagged}
              canPlay={!overview}
              onSeek={seek}
              onTogglePlay={togglePlay}
              onSetRangeStart={setRangeStart}
              onSetRangeEnd={setRangeEnd}
              onClearRange={() => {
                setRange(null);
                setLoop(false);
              }}
              onToggleLoop={() => setLoop((value) => !value)}
            />
          </>
        ) : take ? (
          <CapturePanel
            workspaceRoot={workspaceRoot}
            take={take}
            pending={captureActions.includes(take.id)}
            onStart={() => void runCaptureAction(take.id, () => mocapApi.capture(workspaceRoot, take.id))}
            onCancel={() => void runCaptureAction(take.id, () => mocapApi.cancel(workspaceRoot, take.id))}
            onRoi={(roi) => void runCaptureAction(take.id, () => mocapApi.updateOptions(workspaceRoot, take.id, { roi }))}
          />
        ) : (
          <div className="mc-empty">Select or create a capture</div>
        )}
      </main>
      <aside className="mc-right">
        {take && poseKey && pose ? (
          <>
            <section className="mc-section mc-section--grow">
              <h2 className="ui-eyebrow">3D view</h2>
              <SkeletonView pose={pose} comparison={comparison} frame={frame} selectedJoint={selectedJoint} />
            </section>
            <section className="mc-section">
              <h2 className="ui-eyebrow">Keyframes{editor.busy ? " · computing…" : ""}</h2>
              <KeyframePanel
                edits={editor.edits}
                frame={frame}
                curve={curve}
                onCurve={setCurve}
                editMode={editMode}
                onEditMode={setEditMode}
                dragAllowed={dragAllowed}
                canUndo={editor.canUndo}
                canRedo={editor.canRedo}
                busy={editor.busy || !editor.loaded}
                onChange={editor.change}
                onUndo={editor.undo}
                onRedo={editor.redo}
                onSeek={seek}
              />
            </section>
            <section className="mc-section">
              <h2 className="ui-eyebrow">Joint repair</h2>
              {pose ? (
                <JointRepairPanel
                  pose={pose}
                  edits={editor.edits}
                  joint={selectedJoint}
                  frame={frame}
                  range={range}
                  busy={editor.busy || !editor.loaded || !!view}
                  onChange={editor.change}
                  onSeek={seek}
                />
              ) : null}
            </section>
            <section className="mc-section">
              <h2 className="ui-eyebrow">Issues</h2>
              <IssuesPanel
                issues={issues}
                lowConfidence={lowConfidence}
                inferredCount={pose?.inferred.length ?? 0}
                onSeek={seek}
              />
            </section>
            <section className="mc-section">
              <h2 className="ui-eyebrow">Export</h2>
              <ExportPanel workspaceRoot={workspaceRoot} take={take} range={range} />
              <BlenderFramesPanel
                outputPath={blenderOutput?.takeId === take.id ? blenderOutput.path : undefined}
                frames={exportFrames}
                frame={frame}
                range={range}
                busy={exporting}
                onToggle={() => toggleExportFrame(frame)}
                onAddRange={() =>
                  range &&
                  setExportFrames((current) => {
                    const next = new Set(current);
                    for (let value = range.first; value <= range.last; value++) next.add(value);
                    return [...next].sort((a, b) => a - b);
                  })
                }
                onClear={() => setExportFrames([])}
                onExport={() => void exportBlender()}
              />
            </section>
          </>
        ) : null}
      </aside>
      {creating ? (
        <NewTakeDialog
          workspaceRoot={workspaceRoot}
          onClose={() => setCreating(false)}
          onCreated={(created, start) => {
            setCreating(false);
            setTakes((list) => [created, ...list]);
            setSelectedId(created.id);
            if (start) void runCaptureAction(created.id, () => mocapApi.capture(workspaceRoot, created.id));
          }}
        />
      ) : null}
    </div>
  );
}
