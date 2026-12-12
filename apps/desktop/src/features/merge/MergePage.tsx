import { useCallback, useEffect, useRef, useState } from "react";
import { sameWorkspacePath } from "../../workspace/layout";
import { useWorkspace } from "../../app/useWorkspace";
import { FolderPickerRow } from "../../components/workbench/FolderPickerRow";
import { LogPanel } from "../../components/workbench/LogPanel";
import { useRunWithConfirm } from "../../components/workbench/useRunWithConfirm";
import { useToast } from "../../components/useToast";
import { errMessage } from "../../lib/errors";
import { mergeDatasets, type MergeSource } from "./mergeLogic";
import {
  chooseMergeDirectory,
  loadMergeWorkspace,
  moveMergeValBackToTrain,
  openMergeFolder,
  type MergeTask
} from "./mergeApi";
import { isZipFile, readFileArrayBuffer } from "./mergeZip";
import "./merge.css";

type Props = { onReady?: () => void };

function baseName(path: string) {
  return path.split(/[\\/]/).filter(Boolean).pop() || path;
}

export function MergePage({ onReady }: Props) {
  const { workspaceRoot, chooseWorkspaceFolder } = useWorkspace();
  const { showToast } = useToast();
  const runWithConfirm = useRunWithConfirm();
  const [task, setTask] = useState<MergeTask>("detect");
  const [manualTarget, setManualTarget] = useState<string | null>(null);
  const [workspaceTarget, setWorkspaceTarget] = useState<{ root: string; detect: string; classify: string }>();
  const automaticTarget = workspaceTarget?.root === workspaceRoot ? workspaceTarget[task] : "";
  const targetRoot = (manualTarget ?? automaticTarget).trim();
  const [sources, setSources] = useState<MergeSource[]>([]);
  const [autoRename, setAutoRename] = useState(true);
  const [status, setStatus] = useState("No target folder");
  const [log, setLog] = useState("Ready.");
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState({ value: 0, total: 1, detail: "" });
  const zipInputRef = useRef<HTMLInputElement>(null);

  const showError = useCallback(
    (err: unknown) => showToast(errMessage(err), { variant: "error" }),
    [showToast]
  );

  useEffect(() => {
    let cancelled = false;
    setWorkspaceTarget(undefined);
    setManualTarget(null);
    if (!workspaceRoot.trim()) {
      onReady?.();
      return;
    }
    void loadMergeWorkspace(workspaceRoot).then((info) => {
      if (cancelled) return;
      if (!info.ok) throw new Error(info.error || "Cannot read workspace.");
      setWorkspaceTarget({ root: workspaceRoot, detect: info.detectDataset || "", classify: info.clfDataset || "" });
    }).catch((error) => {
      if (!cancelled) showError(error);
    }).finally(() => {
      if (!cancelled) onReady?.();
    });
    return () => { cancelled = true; };
  }, [workspaceRoot, onReady, showError]);

  async function addSourceFolder() {
    const path = await chooseMergeDirectory("Choose source dataset folder");
    if (!path) return;
    const opened = await openMergeFolder(path);
    if (!opened.ok || !opened.root) {
      showToast(opened.error || "Cannot open folder.", { variant: "error" });
      return;
    }
    if (sources.some((source) => source.kind === "folder" && sameWorkspacePath(source.root, opened.root!))) return;
    setSources((items) => [
      ...items,
      { kind: "folder", root: opened.root!, name: opened.name || baseName(opened.root!) }
    ]);
    setLog(`Added source folder: ${opened.root}`);
  }

  async function addZipFiles(files: File[]) {
    if (running) return;
    const archives = files.filter(isZipFile);
    if (!archives.length) {
      setLog("Drop ZIP files onto the dashed box, or use Add Folder.");
      return;
    }
    const additions: MergeSource[] = [];
    for (const file of archives) {
      if ([...sources, ...additions].some((source) =>
        source.kind === "zip" && source.name === file.name && source.buffer.byteLength === file.size
      )) continue;
      try {
        const buffer = await readFileArrayBuffer(file);
        additions.push({ kind: "zip", name: file.name, buffer });
      } catch (error) {
        showError(error);
      }
    }
    setSources((current) => [...current, ...additions]);
    setLog(`Added ${additions.length} ZIP file(s). Skipped ${files.length - additions.length}.`);
  }

  async function chooseTarget() {
    const path = await chooseMergeDirectory("Choose target dataset folder");
    if (!path) return;
    const opened = await openMergeFolder(path);
    if (!opened.ok || !opened.root) {
      showToast(opened.error || "Cannot open folder.", { variant: "error" });
      return;
    }
    setManualTarget(opened.root);
    setStatus(opened.name || baseName(opened.root));
  }

  function removeSource(index: number) {
    setSources((items) => items.filter((_, i) => i !== index));
  }

  async function runMerge() {
    if (!sources.length || !targetRoot) {
      showToast("Add sources and choose a target first.", { variant: "error" });
      return;
    }
    if (sources.some((source) => source.kind === "folder" && sameWorkspacePath(source.root, targetRoot))) {
      showToast("Target cannot also be a source.", { variant: "error" });
      return;
    }
    await runWithConfirm(
      {
        title: "Merge datasets",
        message: `Merge ${sources.length} source(s) into target?\n\nTarget: ${targetRoot}`,
        confirmLabel: "Merge"
      },
      async () => {
        setRunning(true);
        setProgress({ value: 0, total: 1, detail: "Planning..." });
        try {
          const result = await mergeDatasets({
            sources,
            targetRoot,
            task,
            autoRename,
            onProgress: setProgress,
            onLog: setLog
          });
          setStatus(result.summary);
          if (result.stats.failed) showToast(result.summary, { variant: "error" });
          else showToast(result.summary);
        } catch (err) {
          const message = errMessage(err);
          setStatus(message);
          setLog((prev) => `${prev}\n\n${message}`);
          showError(err);
        } finally {
          setRunning(false);
        }
      }
    );
  }

  async function runValToTrain() {
    if (!targetRoot) {
      showToast("Choose a target folder first.", { variant: "error" });
      return;
    }
    await runWithConfirm(
      {
        title: "Val to train",
        message:
          task === "classify"
            ? "Move classification val images back to train?"
            : "Move detection val back to train?",
        confirmLabel: "Move"
      },
      async () => {
        setRunning(true);
        try {
          const result = await moveMergeValBackToTrain(targetRoot, task);
          setLog(result.message || "Val moved back to train.");
          setStatus("Val → Train finished.");
          showToast(result.message || "Done.", { variant: result.ok === false ? "warning" : "success" });
        } catch (err) {
          showError(err);
        } finally {
          setRunning(false);
        }
      }
    );
  }

  function onDrop(event: React.DragEvent) {
    event.preventDefault();
    event.currentTarget.classList.remove("drop-hover");
    void addZipFiles([...event.dataTransfer.files]);
  }

  return (
    <main className="merge-workspace">
      <section className="panel">
        <div className="panel-header">
          <span>Sources</span>
          <span className="status">{sources.length}</span>
        </div>
        <div className="panel-body">
          <div
            className="merge-drop"
            onDragOver={(e) => {
              e.preventDefault();
              e.currentTarget.classList.add("drop-hover");
            }}
            onDragLeave={(e) => e.currentTarget.classList.remove("drop-hover")}
            onDrop={onDrop}
          >
            Drop ZIP files here or use Add Folder.
          </div>
          <div className="row" style={{ marginTop: 12 }}>
            <button
              className="primary"
              type="button"
              onClick={() => chooseWorkspaceFolder().catch(showError)}
              disabled={running}
            >
              Open Workspace
            </button>
            <button
              className="primary"
              type="button"
              onClick={() => void addSourceFolder().catch(showError)}
              disabled={running}
            >
              Add Folder
            </button>
            <button type="button" onClick={() => zipInputRef.current?.click()} disabled={running}>
              Add ZIP
            </button>
            <button type="button" onClick={() => setSources([])} disabled={running || !sources.length}>
              Clear
            </button>
          </div>
          <input
            ref={zipInputRef}
            type="file"
            accept=".zip,application/zip"
            multiple
            hidden
            onChange={(e) => {
              const files = [...(e.target.files || [])];
              void addZipFiles(files);
              e.target.value = "";
            }}
          />
          <div className="merge-list">
            {sources.length ? (
              sources.map((source, index) => (
                <div className="merge-source" key={`${source.kind}-${source.name}-${index}`}
                  data-explorer-path={source.kind === "folder" ? source.root : undefined}>
                  <span>{source.name}</span>
                  <button type="button" onClick={() => removeSource(index)} disabled={running}>
                    Remove
                  </button>
                </div>
              ))
            ) : (
              <div className="empty">No source folders or ZIP files added.</div>
            )}
          </div>
        </div>
      </section>

      <section className="panel">
        <div className="panel-header">
          <span>Merge Output</span>
          <span className="status" data-explorer-path={targetRoot || undefined}>{targetRoot || status}</span>
        </div>
        <div className="panel-body">
          <div className="segmented merge-task-segmented">
            <label>
              <input
                type="radio"
                name="mergeTask"
                value="detect"
                checked={task === "detect"}
                onChange={() => setTask("detect")}
                disabled={running}
              />
              Detect
            </label>
            <label>
              <input
                type="radio"
                name="mergeTask"
                value="classify"
                checked={task === "classify"}
                onChange={() => setTask("classify")}
                disabled={running}
              />
              Classify
            </label>
          </div>
          <FolderPickerRow
            label="Target folder"
            value={targetRoot}
            browseLabel="Target Folder"
            disabled={running}
            readOnly={false}
            onChange={setManualTarget}
            onBrowse={() => void chooseTarget().catch(showError)}
          />
          {manualTarget !== null && automaticTarget ? (
            <button type="button" disabled={running} onClick={() => setManualTarget(null)}>
              Use workspace {task} folder
            </button>
          ) : null}
          <div className="row merge-actions-row">
            <button
              className="primary"
              type="button"
              onClick={() => void runMerge()}
              disabled={running || !sources.length || !targetRoot}
            >
              Merge
            </button>
            <label>
              <input
                type="checkbox"
                checked={autoRename}
                onChange={(e) => setAutoRename(e.target.checked)}
                disabled={running}
              />{" "}
              Auto rename conflicts
            </label>
          </div>
          <div className="merge-val-train-card">
            <div className="group-title">Val → Train</div>
            <div className="row">
              <button type="button" onClick={() => void runValToTrain()} disabled={running || !targetRoot}>
                Val → Train
              </button>
            </div>
          </div>
          <div style={{ marginTop: 12 }}>
            <LogPanel>{log}</LogPanel>
          </div>
        </div>
      </section>

      {running ? (
        <div className="export-progress-overlay merge-progress-overlay">
          <div className="export-progress-card" role="dialog" aria-labelledby="mergeProgressTitle">
            <h2 id="mergeProgressTitle">Merging</h2>
            <progress value={progress.value} max={progress.total || 1} />
            <div className="export-progress-count">
              {progress.value} / {progress.total}
            </div>
            <div className="export-progress-detail">{progress.detail}</div>
          </div>
        </div>
      ) : null}
    </main>
  );
}
