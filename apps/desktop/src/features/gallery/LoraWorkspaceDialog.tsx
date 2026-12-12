import { useState } from "react";
import { PathField } from "../../components/PathField";
import { chooseFile } from "../../lib/tauri";
import { Dialog } from "./GalleryDialogs";
import { galleryApi, type LoraWorkspace, type WorkspaceFormat, type TrainingModel } from "./galleryApi";
import { errorText } from "./useGallery";

const PATH_LABELS = { renders: "渲染", archives: "封存", datasets: "训练集", loras: "LoRA 权重" };
const LABELS: Record<WorkspaceFormat, string> = { noobai: "NoobAI", anima: "Anima" };
const GPUS: Record<string, string> = { "4060": "RTX 4060", "5070ti": "RTX 5070 Ti", "4090": "RTX 4090" };

export function LoraWorkspaceDialog({ selected, onUse, onImport, onClose }: {
  selected?: LoraWorkspace;
  onUse: (workspace: LoraWorkspace) => void;
  onImport: (rootId: string) => void;
  onClose: () => void;
}) {
  const [folder, setFolder] = useState(selected?.folder ?? "");
  const [workspace, setWorkspace] = useState(selected);
  const [draft, setDraft] = useState(selected?.document);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [custom, setCustom] = useState<LoraWorkspace["assignment"]>();
  const [prepared, setPrepared] = useState<{ datasetConfig: string; weightsDirectory: string; count: number; format: WorkspaceFormat; trainingModel: TrainingModel }>();

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (failure) { setError(errorText(failure)); }
    finally { setBusy(false); }
  }

  function load(next: LoraWorkspace) {
    setFolder(next.folder);
    setWorkspace(next);
    setCustom(undefined);
    setDraft(next.document);
    setPrepared(undefined);
  }
  const changed = Boolean(custom) || JSON.stringify(workspace?.document ?? null) !== JSON.stringify(draft ?? null);
  const assignment = custom ?? draft?.profiles[draft.profile];

  return (
    <Dialog title="LoRA NAS 工作区" wide onClose={() => { if (!busy) onClose(); }} footer={<>
      <button type="button" disabled={busy} onClick={onClose}>关闭</button>
      <button type="button" className="ui-btn--solid" disabled={busy || !workspace || !draft}
        onClick={() => void run(async () => {
          if (!workspace || !draft) return;
          const { character, paths, profile, sampleActions, version, renderRoot } = draft;
          if (changed) load(await galleryApi.saveLoraWorkspace(workspace.folder, workspace.revision,
            { character, paths, profile, sampleActions, version, renderRoot, assignment: custom }));
          onUse(await galleryApi.useLoraWorkspace(workspace.folder));
        })}>
        {changed ? "保存并使用" : "使用此工作区"}
      </button>
    </>}>
      <button type="button" className="ui-btn--solid" disabled={busy || changed} onClick={() => void run(async () => {
        const folders = await galleryApi.loraFolders();
        const model = await chooseFile("选择角色 Blender 文件", [{ name: "Blender", extensions: ["blend"] }], folders.models);
        if (model) load(await galleryApi.workspaceFromModel(model));
      })}>选择 .blend 新建或打开工作区…</button>
      <PathField label="工作区文件夹" value={folder} disabled={busy} onChange={(value) => { setFolder(value); setWorkspace(undefined); setDraft(undefined); setPrepared(undefined); }} />
      <button type="button" disabled={busy || !folder.trim()} onClick={() => void run(async () => load(await galleryApi.openLoraWorkspace(folder.trim())))}>
        打开 workspace.json
      </button>
      {workspace && draft ? (
        <fieldset className="lora-review" disabled={busy} style={{ border: 0, padding: 0, minWidth: 0 }}>
          <h3>{draft.name}</h3>
          <p>本机 {workspace.machine.gpu || "GPU 未检测到"}</p>
          <div className="ui-field-row">
            <label className="ui-field"><span className="ui-field__label">数据集版本</span>
              <input value={draft.version} onChange={(event) => setDraft({ ...draft, version: event.target.value })} />
            </label>
            <label className="ui-field"><span className="ui-field__label">动作范围</span>
              <select value={draft.sampleActions === null ? "all" : "sample"}
                onChange={(event) => setDraft({ ...draft, sampleActions: event.target.value === "all" ? null : 2 })}>
                <option value="sample">小样</option>
                <option value="all">全部动作</option>
              </select>
            </label>
            {draft.sampleActions !== null ? (
              <label className="ui-field"><span className="ui-field__label">小样动作数</span>
                <input type="number" min={1} max={30} value={draft.sampleActions}
                  onChange={(event) => setDraft({ ...draft, sampleActions: Number(event.target.value) })} />
              </label>
            ) : null}
            <label className="ui-field"><span className="ui-field__label">机器分工</span>
              <select value={custom ? "" : draft.profile} onChange={(event) => {
                if (!event.target.value) setCustom(draft.profiles[draft.profile]);
                else {
                  setCustom(undefined);
                  setDraft({ ...draft, profile: event.target.value });
                }
              }}>
                {Object.entries(draft.profiles).map(([name, machines]) =>
                  <option key={name} value={name}>{name} · {machines.prepare} → {machines.train}</option>)}
                <option value="">自定义分工…</option>
              </select>
            </label>
          </div>
          {custom ? <div className="ui-field-row">
            {(["prepare", "train"] as const).map((stage) => (
              <label className="ui-field" key={stage}>
                <span className="ui-field__label">{stage === "prepare" ? "渲染与数据准备" : "接收训练集"}</span>
                <select value={custom[stage]} onChange={(event) => setCustom({ ...custom, [stage]: event.target.value })}>
                  {Object.entries(GPUS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
                </select>
              </label>
            ))}
          </div> : null}
          {assignment ? <p>渲染与数据准备 {GPUS[assignment.prepare]} · 接收训练集 {GPUS[assignment.train]}</p> : null}
          {assignment && workspace.machine.id !== assignment.prepare && workspace.machine.id !== assignment.train ?
            <p className="gal-warn">本机不匹配当前分工，只能查看和修改设置。</p> : null}
          <PathField label="角色 Blender 文件" kind="file" value={draft.character.blend}
            onChange={(blend) => setDraft({ ...draft, character: { ...draft.character, blend } })} />
          <div className="ui-field-row">
            {(["trigger", "outfitTrigger"] as const).map((key) =>
              <label className="ui-field" key={key}><span className="ui-field__label">{key === "trigger" ? "角色触发词" : "服装触发词"}</span>
                <input value={draft.character[key]} onChange={(event) => setDraft({
                  ...draft, character: { ...draft.character, [key]: event.target.value }
                })} /></label>)}
          </div>
          <PathField label="共享图集角色文件夹（可选）" value={draft.renderRoot ?? ""}
            onChange={(renderRoot) => setDraft({ ...draft, renderRoot })} />
          {!changed ? <p data-explorer-path={workspace.resolved.render}>本批图集 <code>{workspace.resolved.render}</code></p> : null}
          <details>
            <summary>相对于工作区的输出目录</summary>
            {Object.entries(draft.paths).map(([key, value]) => (
              <label className="ui-field" key={key}><span className="ui-field__label">{PATH_LABELS[key as keyof typeof PATH_LABELS]}</span>
                <input value={value} disabled={key === "renders" && Boolean(draft.renderRoot?.trim())}
                  onChange={(event) => setDraft({ ...draft, paths: { ...draft.paths, [key]: event.target.value } })} />
              </label>
            ))}
          </details>
          {!changed && workspace.status.rendered ? (
            <button type="button" disabled={busy || workspace.machine.id !== workspace.assignment.prepare}
              onClick={() => void run(async () => {
                const root = await galleryApi.addRoot({ path: workspace.resolved.render, source: "Blender training renders", recursive: false });
                onImport(root.id);
                onUse(await galleryApi.useLoraWorkspace(workspace.folder));
              })}>打开本版渲染图集</button>
          ) : null}
          {!changed ? workspace.trainingModels.map((model) => (
            <div key={model.id} className="lora-review__model">
              <strong>{model.name} · {workspace.status.exported[model.id] ? "训练集已交接" : "待导出"}</strong>
              {model.path ? <p data-explorer-path={model.path}>底模 <code>{model.path}</code></p> : null}
              <p data-explorer-path={workspace.resolved.datasets[model.id]}>{LABELS[model.format]} 训练集 <code>{workspace.resolved.datasets[model.id]}</code></p>
              <p data-explorer-path={workspace.resolved.loras[model.id]}>权重目录 <code>{workspace.resolved.loras[model.id]}</code></p>
              {workspace.status.exported[model.id] ? <button type="button" disabled={busy || workspace.machine.id !== workspace.assignment.train}
                onClick={() => void run(async () => {
                  setPrepared(undefined);
                  setPrepared(await galleryApi.prepareLoraWorkspaceTraining(workspace.folder, model, workspace.revision));
                })}>
                校验并接收训练集
              </button> : null}
            </div>
          )) : null}
          {!changed && prepared ? <div role="status">
            <p>{prepared.trainingModel.name} · {prepared.count} 张校验通过</p>
            <p data-explorer-path={prepared.datasetConfig}>本机训练配置 <code>{prepared.datasetConfig}</code></p>
            <p data-explorer-path={prepared.weightsDirectory}>权重输出目录 <code>{prepared.weightsDirectory}</code></p>
          </div> : null}
        </fieldset>
      ) : null}
      {error ? <p className="ui-error" role="alert">{error}</p> : null}
    </Dialog>
  );
}
