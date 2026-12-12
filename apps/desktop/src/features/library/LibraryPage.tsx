import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createSnapshot,
  deleteSnapshot,
  getDefaultDatasetExport,
  listSnapshots,
  openDirectory,
  previewImageDetectionExport,
  restoreSnapshot,
  type DefaultDatasetExport,
  type ExportResult,
  type ImageDetectionExportPreview,
  type WorkspaceSnapshot
} from "../../api";
import { YOLO_NAV_GROUPS, type NavItem } from "../../app/navigation";
import { WORKSPACE_PATHS, workspaceAbsolute, workspaceDisplayName } from "../../workspace/layout";
import { useWorkspace } from "../../app/useWorkspace";
import { IconChevronRight, IconLayers } from "../../ui/icons";
import { useImagePoolBadge } from "../image-pool/useImagePoolBadge";
import { runExportDatasetJob } from "../inbox/exportJob";
import { errMessage } from "../../lib/errors";
import { useWorkspaceClasses } from "../workspace/useWorkspaceClasses";
import { activeClfClassDefs, activeDetectClassDefs } from "../workspace/workspaceClassTaxonomy";
import "./library.css";

type Props = {
  active?: boolean;
  onReady?: () => void;
};

const STAGE_IDS = new Set(["data", "annotate", "curate", "ship", "automate"]);

function formatTime(iso: string) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

/** Datasets are products of the workspace: written fresh into exports/dataset on demand. */
function ExportCard({ root, active }: { root: string; active: boolean }) {
  const { openBoxLabel } = useWorkspace();
  const [progress, setProgress] = useState<{ done: number; total: number; detail: string } | null>(null);
  const [result, setResult] = useState<Partial<ExportResult> | null>(null);
  const [error, setError] = useState("");

  const [receipt, setReceipt] = useState<DefaultDatasetExport | null>(null);
  const [receiptError, setReceiptError] = useState("");
  const latestReceipt = useRef(0);
  const [preflight, setPreflight] = useState<ImageDetectionExportPreview | null>(null);
  const [preflightBusy, setPreflightBusy] = useState(false);
  const [preflightError, setPreflightError] = useState("");
  const [problemPages, setProblemPages] = useState({ missing: 0, unreviewedEmpty: 0, invalid: 0 });
  const problemsByStatus = useMemo(() => {
    type Problem = ImageDetectionExportPreview["problems"][number];
    const groups: Record<Problem["status"], Problem[]> = { missing: [], unreviewedEmpty: [], invalid: [] };
    for (const problem of preflight?.problems ?? []) groups[problem.status].push(problem);
    return groups;
  }, [preflight]);

  async function checkDetectionExport() {
    setPreflightBusy(true);
    setProblemPages({ missing: 0, unreviewedEmpty: 0, invalid: 0 });
    setPreflight(null);
    setPreflightError("");
    try {
      setPreflight(await previewImageDetectionExport(root));
    } catch (err) {
      setPreflightError(errMessage(err));
    } finally {
      setPreflightBusy(false);
    }
  }

  function downloadDetectionProblems() {
    if (!preflight?.problems.length) return;
    const report = { stillImagesChecked: preflight.total, problems: preflight.problems };
    const blob = new Blob([JSON.stringify(report, null, 2) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "detection-preflight-problems.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const refreshReceipt = useCallback(async () => {
    const ticket = ++latestReceipt.current;
    try {
      const saved = await getDefaultDatasetExport(root);
      if (ticket !== latestReceipt.current) return;
      setReceipt(saved);
      setReceiptError("");
      return saved;
    } catch {
      if (ticket !== latestReceipt.current) return;
      setReceipt(null);
      setReceiptError("Could not check the saved export. Reopen Library to retry.");
    }
  }, [root]);

  useEffect(() => {
    if (!active) return;
    void refreshReceipt();
    return () => { latestReceipt.current++; };
  }, [active, refreshReceipt]);

  async function openSavedExport() {
    const saved = await refreshReceipt();
    if (saved?.status !== "available") return;
    try {
      if (!(await openDirectory(saved.exportRoot))) setReceiptError("Could not open the last export folder.");
    } catch (err) {
      setReceiptError(errMessage(err));
    }
  }

  async function exportDataset() {
    setError("");
    setResult(null);
    setPreflight(null);
    setPreflightError("");
    setProgress({ done: 0, total: 1, detail: "Preparing export…" });
    try {
      setResult(
        await runExportDatasetJob(root, { rebuild: true }, (done, total, detail) => setProgress({ done, total, detail }))
      );
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setProgress(null);
      void refreshReceipt();
    }
  }

  return (
    <section className="ui-card ov-versions">
      <div className="ui-card__head">
        <div className="ui-card__title">Dataset export</div>
        <div className="ov-export__actions">
          <button type="button" onClick={() => void checkDetectionExport()} disabled={preflightBusy || progress !== null}>
            {preflightBusy ? "Checking…" : "Check detection export"}
          </button>
          <button type="button" onClick={() => void exportDataset()} disabled={preflightBusy || progress !== null}>
            {progress ? `Exporting ${progress.done}/${progress.total}…` : "Export dataset"}
          </button>
        </div>
      </div>
      {preflight && (
        <div className="ov-export" role="status">
          <span>
            Still images eligible for detection export: {preflight.total}. {preflight.annotated} with annotations;{" "}
            {preflight.negative} confirmed no objects; {preflight.missing} missing labels;{" "}
            {preflight.unreviewedEmpty} unreviewed empty labels; {preflight.invalid} invalid or conflicting.
            Video frames and classification are not included in this check.
          </span>
          {(preflight.missing > 0 || preflight.unreviewedEmpty > 0) && (
            <span>Missing or unreviewed empty labels will be skipped. For real negatives, use Label → Confirm No Objects.</span>
          )}
          {([
            ["missing", "Missing labels"],
            ["unreviewedEmpty", "Unreviewed empty labels"],
            ["invalid", "Invalid or conflicting labels"],
          ] as const).map(([status, title]) => {
            const files = problemsByStatus[status];
            if (!files.length) return null;
            const pageSize = 5;
            const offset = pageSize * problemPages[status];
            const end = Math.min(offset + pageSize, files.length);
            return (
              <div key={status} aria-label={title}>
                <span aria-live="polite">{title} ({offset + 1}–{end} of {files.length})</span>
                <ul className="ov-export__warnings">
                  {files.slice(offset, end).map(({ filename, detail }) => (
                    <li key={filename} data-explorer-path={workspaceAbsolute(root, `${WORKSPACE_PATHS.media}/${filename}`)}>
                      {status === "invalid" ? (
                        <span><strong>{filename}</strong> · {detail}</span>
                      ) : (
                        <button type="button" className="ui-btn--ghost ui-btn--sm"
                          aria-label={`Open ${filename} in Label`} onClick={() => void openBoxLabel(filename)}>
                          {filename}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
                {files.length > pageSize && (
                  <div className="ov-export__actions">
                    <button type="button" className="ui-btn--sm" aria-label={`Previous ${title.toLowerCase()} page`}
                      disabled={offset === 0} onClick={() => setProblemPages(pages => ({ ...pages, [status]: Math.max(0, pages[status] - 1) }))}>
                      Previous
                    </button>
                    <button type="button" className="ui-btn--sm" aria-label={`Next ${title.toLowerCase()} page`}
                      disabled={end === files.length} onClick={() => setProblemPages(pages => ({ ...pages, [status]: Math.min(Math.ceil(files.length / pageSize) - 1, pages[status] + 1) }))}>
                      Next
                    </button>
                  </div>
                )}
              </div>
            );
          })}
          {preflight.problems.length > 0 && (
            <button type="button" className="ui-btn--ghost ui-btn--sm" onClick={downloadDetectionProblems}>
              Download all {preflight.problems.length} problems (JSON)
            </button>
          )}
          {preflight.invalid > 0 && <span>Resolve invalid or conflicting labels before exporting.</span>}
        </div>
      )}
      {preflightError && <div className="ui-error ov-versions__error">{preflightError}</div>}
      {progress?.detail && <div className="ov-export">{progress.detail}</div>}
      {receipt?.status === "available" ? (
        <div className="ov-export" data-explorer-path={receipt.exportRoot} aria-label="Last published workspace export">
          <span>
            Last published here: {formatTime(receipt.exportedAt)}.
            {!result ? ` Last run: ${receipt.detectImages} detection, ${receipt.classifyImages} classification${receipt.detectSkipped ? ` (skipped ${receipt.detectSkipped} detection)` : ""}.` : ""}
          </span>
          {!result && <button type="button" className="ui-btn--ghost ui-btn--sm" onClick={() => void openSavedExport()}>
            Open last export folder
          </button>}
        </div>
      ) : receipt?.status === "unverified" ? (
        <div className="ov-export">An older export exists, but its completion wasn't recorded. Export again to save a verified receipt.</div>
      ) : receipt?.status === "unavailable" ? (
        <div className="ov-export">The saved workspace export is incomplete or unavailable.</div>
      ) : receipt?.status === "missing" ? (
        <div className="ov-export">No export is saved in this workspace yet.</div>
      ) : null}
      {receiptError && <div className="ui-error ov-versions__error">{receiptError}</div>}
      {result ? (
        <div className="ov-export" data-explorer-path={result.exportRoot}>
          <span>
            {result.detectImages ?? 0} detect images · {result.clfImages ?? 0} classify images
            {result.videoFrames ? ` (incl. ${result.videoFrames} video frames)` : ""} ·{" "}
            {result.labelsPlaced ?? 0} labels
            {result.skippedRows ? ` · ${result.skippedRows} skipped` : ""}
          </span>
          {result.exportRoot ? (
            <button
              type="button"
              className="ui-btn--ghost ui-btn--sm"
              onClick={() => void openDirectory(result.exportRoot!)}
            >
              Open folder
            </button>
          ) : null}
          {result.warnings?.length ? (
            <ul className="ov-export__warnings">
              {result.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {error ? <div className="ui-error ov-versions__error">{error}</div> : null}
    </section>
  );
}

/** Annotation snapshots: labels and classes only, so they are cheap to take often. */
function SnapshotsCard({ root }: { root: string }) {
  const [snapshots, setSnapshots] = useState<WorkspaceSnapshot[] | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async () => {
    try {
      setSnapshots((await listSnapshots(root)).snapshots);
    } catch (err) {
      setError(errMessage(err));
    }
  }, [root]);

  useEffect(() => {
    setSnapshots(null);
    setNotice("");
    void refresh();
  }, [refresh]);

  async function run(action: string, callback: () => Promise<void>) {
    if (busy) return;
    setBusy(action);
    setError("");
    setNotice("");
    try {
      await callback();
      await refresh();
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setBusy("");
    }
  }

  const restore = (id: string) =>
    run(id, async () => {
      if (
        !window.confirm(
          `Replace the current labels and classes with ${id}? The current state is snapshotted first.`
        )
      )
        return;
      await restoreSnapshot(root, id);
      // Open editors hold labels in memory; reload so nothing stale is saved over the restored files.
      window.location.reload();
    });

  const remove = (id: string) =>
    run(id, async () => {
      if (!window.confirm(`Delete snapshot ${id}? This cannot be undone.`)) return;
      await deleteSnapshot(root, id);
    });

  const list = snapshots ? [...snapshots].reverse() : [];

  return (
    <section className="ui-card ov-versions">
      <div className="ui-card__head">
        <div className="ui-card__title">Snapshots</div>
      </div>
      <form
        className="ov-versions__new"
        onSubmit={(event) => {
          event.preventDefault();
          void run("create", async () => {
            const created = await createSnapshot(root, note.trim());
            setNote("");
            setNotice(`Saved ${created.created.id}.`);
          });
        }}
      >
        <input
          type="text"
          value={note}
          placeholder="Note (optional)"
          onChange={(event) => setNote(event.target.value)}
          disabled={busy !== ""}
        />
        <button type="submit" disabled={busy !== ""}>
          {busy === "create" ? "Saving…" : "Take snapshot"}
        </button>
      </form>
      <div className="ov-versions__list">
        {snapshots === null ? (
          <div className="ov-versions__empty">Loading…</div>
        ) : list.length === 0 ? (
          <div className="ov-versions__empty">No snapshots yet.</div>
        ) : (
          list.map((snapshot) => (
            <div key={snapshot.id} className="ov-version"
              data-explorer-path={workspaceAbsolute(root, `${WORKSPACE_PATHS.versions}/${snapshot.id}`)}>
              <IconLayers size={15} />
              <strong>{snapshot.id}</strong>
              <span className="ov-version__src">
                {snapshot.note || formatTime(snapshot.createdAt)}
                {snapshot.note ? ` · ${formatTime(snapshot.createdAt)}` : ""} · {snapshot.imageLabels} image
                labels
                {snapshot.videoLabels ? `, ${snapshot.videoLabels} videos` : ""}
              </span>
              <button
                type="button"
                className="ui-btn--ghost ui-btn--sm"
                onClick={() => void restore(snapshot.id)}
                disabled={busy !== ""}
              >
                {busy === snapshot.id ? "Working…" : "Restore"}
              </button>
              <button
                type="button"
                className="ui-btn--ghost ui-btn--sm"
                onClick={() => void remove(snapshot.id)}
                disabled={busy !== ""}
              >
                Delete
              </button>
            </div>
          ))
        )}
      </div>
      {notice ? <div className="ui-field__hint">{notice}</div> : null}
      {error ? <div className="ui-error ov-versions__error">{error}</div> : null}
    </section>
  );
}

export function LibraryPage({ active = true, onReady }: Props) {
  const { workspaceRoot, setActiveTab, setImageWorkspaceTab } = useWorkspace();
  const { imagePoolNewCount } = useImagePoolBadge();
  const { manifest, load } = useWorkspaceClasses(workspaceRoot);

  useEffect(() => {
    onReady?.();
  }, [onReady]);

  useEffect(() => {
    if (workspaceRoot.trim()) void load();
  }, [load, workspaceRoot]);

  const detectCount = manifest ? activeDetectClassDefs(manifest).length : null;
  const clfCount = manifest ? activeClfClassDefs(manifest).length : null;

  function go(item: NavItem) {
    if (item.target.imageTab) setImageWorkspaceTab(item.target.imageTab);
    setActiveTab(item.target.tab);
  }

  const stages = YOLO_NAV_GROUPS.filter((group) => STAGE_IDS.has(group.id));

  return (
    <div className="ui-page">
      <div className="ui-page__inner ov-page">
        <header className="ov-hero">
          <h1 className="ov-hero__name">{workspaceDisplayName(workspaceRoot)}</h1>
          <code className="ov-hero__path" data-explorer-path={workspaceRoot || undefined}>{workspaceRoot}</code>
          <div className="ov-hero__stats">
            <button type="button" className="ov-stat" onClick={() => setActiveTab("classes")}>
              <span className="ov-stat__value">{detectCount ?? "—"}</span>
              <span className="ov-stat__label">detection classes</span>
            </button>
            <button type="button" className="ov-stat" onClick={() => setActiveTab("classes")}>
              <span className="ov-stat__value">{clfCount ?? "—"}</span>
              <span className="ov-stat__label">classification classes</span>
            </button>
            <button
              type="button"
              className="ov-stat"
              onClick={() => {
                setImageWorkspaceTab("image-pool");
                setActiveTab("image-pool");
              }}
            >
              <span className="ov-stat__value">{imagePoolNewCount}</span>
              <span className="ov-stat__label">new in image pool</span>
            </button>
          </div>
        </header>

        <section className="ov-pipeline" aria-label="Pipeline">
          {stages.map((group, index) => (
            <div key={group.id} className="ov-stage">
              <div className="ov-stage__head">
                <span className="ov-stage__index">{String(index + 1).padStart(2, "0")}</span>
                <span className="ov-stage__title">{group.label}</span>
              </div>
              <div className="ov-stage__tools">
                {group.items.map((item) => {
                  const Icon = item.icon;
                  return (
                    <button key={item.id} type="button" className="ov-tool" onClick={() => go(item)}>
                      <Icon size={15} />
                      <span className="ov-tool__label">{item.label}</span>
                      <IconChevronRight size={14} className="ov-tool__chev" />
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </section>

        {workspaceRoot ? <ExportCard key={workspaceRoot} root={workspaceRoot} active={active} /> : null}
        {workspaceRoot ? <SnapshotsCard root={workspaceRoot} /> : null}
      </div>
    </div>
  );
}
