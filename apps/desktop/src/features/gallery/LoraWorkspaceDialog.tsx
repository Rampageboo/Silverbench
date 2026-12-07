import { useState } from "react";
import { PathField } from "../../components/PathField";
import { Dialog } from "./GalleryDialogs";
import { galleryApi, type LoraWorkspace, type WorkspaceFormat } from "./galleryApi";
import { errorText } from "./useGallery";

const PATH_LABELS = { renders: "渲染", archives: "封存", datasets: "训练集", loras: "LoRA 权重" };
const LABELS: Record<WorkspaceFormat, string> = { noobai: "NoobAI", anima: "Anima" };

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
  const [prepared, setPrepared] = useState<{ datasetConfig: string; weightsDirectory: string; count: number }>();

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (failure) { setError(errorText(failure)); }
    finally { setBusy(false); }
  }

  function load(next: LoraWorkspace) {
    setWorkspace(next);
    setDraft(next.document);
    setPrepared(undefined);
  }
  const changed = JSON.stringify(workspace?.document ?? null) !== JSON.stringify(draft ?? null);
  const assignment = draft?.profiles[draft.profile];

  return (
    <Dialog title="LoRA NAS 工作区" wide onClose={onClose} footer={<>
      <button type="button" onClick={onClose}>关闭</button>
      <button type="button" className="ui-btn--solid" disabled={busy || !workspace || !draft}
        onClick={() => void run(async () => {
          if (!workspace || !draft) return;
          const { character, paths, profile, sampleActions, version } = draft;
          if (changed) await galleryApi.saveLoraWorkspace(workspace.folder, workspace.revision,
            { character, paths, profile, sampleActions, version });
          onUse(await galleryApi.useLoraWorkspace(workspace.folder));
        })}>
        {changed ? "保存并使用" : "使用此工作区"}
      </button>
    </>}>
      <PathField label="工作区文件夹" value={folder} disabled={busy} onChange={(value) => { setFolder(value); setWorkspace(undefined); setDraft(undefined); setPrepared(undefined); }} />
      <button type="button" disabled={busy || !folder.trim()} onClick={() => void run(async () => load(await galleryApi.openLoraWorkspace(folder.trim())))}>
        打开 workspace.json
      </button>
      {workspace && draft ? (
        <div className="lora-review">
          <h3>{draft.name}</h3>
          <p>本机 {workspace.machine.gpu || "GPU 未检测到"}</p>
          <div className="ui-field-row">
            <label className="ui-field"><span className="ui-field__label">数据集版本</span>
              <input value={draft.version} onChange={(event) => setDraft({ ...draft, version: event.target.value })} />
            </label>
            <label className="ui-field"><span className="ui-field__label">小样动作数</span>
              <input type="number" min={1} max={30} value={draft.sampleActions}
                onChange={(event) => setDraft({ ...draft, sampleActions: Number(event.target.value) })} />
            </label>
            <label className="ui-field"><span className="ui-field__label">机器分工</span>
              <select value={draft.profile} onChange={(event) => setDraft({ ...draft, profile: event.target.value })}>
                {Object.keys(draft.profiles).map((profile) =>
                  <option key={profile} value={profile}>{profile === "split" ? "5070 Ti 准备 · 4090 训练" : profile === "all-4090" ? "4090 一条龙" : profile}</option>)}
              </select>
            </label>
          </div>
          <p>数据准备 {assignment?.prepare} · 训练 {assignment?.train}</p>
          <PathField label="角色 Blender 文件" kind="file" value={draft.character.blend}
            onChange={(blend) => setDraft({ ...draft, character: { ...draft.character, blend } })} />
          <div className="ui-field-row">
            {(["trigger", "outfitTrigger"] as const).map((key) =>
              <label className="ui-field" key={key}><span className="ui-field__label">{key === "trigger" ? "角色触发词" : "服装触发词"}</span>
                <input value={draft.character[key]} onChange={(event) => setDraft({
                  ...draft, character: { ...draft.character, [key]: event.target.value }
                })} /></label>)}
          </div>
          <details>
            <summary>相对于工作区的输出目录</summary>
            {Object.entries(draft.paths).map(([key, value]) => (
              <label className="ui-field" key={key}><span className="ui-field__label">{PATH_LABELS[key as keyof typeof PATH_LABELS]}</span>
                <input value={value} onChange={(event) => setDraft({ ...draft, paths: { ...draft.paths, [key]: event.target.value } })} />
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
          {!changed ? (["noobai", "anima"] as const).map((format) => (
            <div key={format} className="lora-review__model">
              <strong>{LABELS[format]} · {workspace.status.exported[format] ? "训练集已交接" : "待导出"}</strong>
              <p>{workspace.resolved.datasets[format]}</p>
              {workspace.status.exported[format] ? <button type="button" disabled={busy || workspace.machine.id !== workspace.assignment.train}
                onClick={() => void run(async () => setPrepared(await galleryApi.prepareLoraWorkspaceTraining(workspace.folder, format)))}>
                校验并接收训练集
              </button> : null}
            </div>
          )) : null}
          {prepared ? <div role="status">
            <p>{prepared.count} 张校验通过</p>
            <p>本机训练配置 <code>{prepared.datasetConfig}</code></p>
            <p>权重输出目录 <code>{prepared.weightsDirectory}</code></p>
          </div> : null}
        </div>
      ) : null}
      {error ? <p className="ui-error" role="alert">{error}</p> : null}
    </Dialog>
  );
}
