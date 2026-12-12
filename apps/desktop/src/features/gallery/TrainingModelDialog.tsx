import { useState } from "react";
import { PathField } from "../../components/PathField";
import { Dialog } from "./GalleryDialogs";
import { galleryApi, type TrainingModel, type WorkspaceFormat } from "./galleryApi";
import { errorText } from "./useGallery";

export function TrainingModelDialog({ onClose, onAdded }: {
  onClose: () => void;
  onAdded: (model: TrainingModel) => void;
}) {
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [format, setFormat] = useState<WorkspaceFormat>("anima");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function add() {
    setBusy(true);
    setError("");
    try {
      const model = await galleryApi.addTrainingModel({ name: name.trim(), path: path.trim(), format });
      onAdded(model);
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title="添加训练模型" onClose={() => { if (!busy) onClose(); }} footer={<>
      <button type="button" disabled={busy} onClick={onClose}>取消</button>
      <button type="button" className="ui-btn--solid" disabled={busy || !name.trim()} onClick={() => void add()}>
        {busy ? "保存中…" : "保存并选用"}
      </button>
    </>}>
      <label className="ui-field">
        <span className="ui-field__label">模型名称</span>
        <input value={name} disabled={busy} placeholder="例如 Anima Preview 2" maxLength={64}
          onChange={(event) => setName(event.target.value)} />
      </label>
      <label className="ui-field">
        <span className="ui-field__label">训练标注格式</span>
        <select value={format} disabled={busy} onChange={(event) => setFormat(event.target.value as WorkspaceFormat)}>
          <option value="anima">Anima · .atxt</option>
          <option value="noobai">NoobAI · .txt</option>
        </select>
      </label>
      <PathField label="底模文件（可选）" value={path} kind="file" disabled={busy}
        filters={[{ name: "模型权重", extensions: ["safetensors", "ckpt", "pt", "pth", "bin", "gguf"] }]}
        onChange={(file) => {
          setPath(file);
          if (!name.trim()) setName(file.split(/[\\/]/).pop()?.replace(/\.[^.]+$/, "").slice(0, 64) ?? "");
        }}
        hint="模型列表保存在共享 LoRA 目录。底模文件只记录路径。" />
      {error ? <p role="alert" className="ui-error">{error}</p> : null}
    </Dialog>
  );
}
