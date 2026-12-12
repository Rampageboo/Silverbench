import { useEffect, useState } from "react";
import { PathField } from "../../components/PathField";
import { Dialog } from "./GalleryDialogs";
import { galleryApi, type LoraFolders } from "./galleryApi";
import { errorText } from "./useGallery";

const fields = [
  ["models", "角色模型", "选择角色 .blend 时从这里开始浏览。"],
  ["renders", "角色图集", "按角色和批次保存渲染图、原始标注和双模型标签清单。"],
  ["loras", "LoRA 工作区", "按角色存放训练集、封存包和交给外部训练器的权重输出目录。"]
] as const;

export function LoraFoldersDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [draft, setDraft] = useState<LoraFolders>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    galleryApi.loraFolders(controller.signal).then(setDraft).catch((reason) => {
      if (!controller.signal.aborted) setError(errorText(reason));
    });
    return () => controller.abort();
  }, []);

  async function save() {
    if (!draft || saving) return;
    setSaving(true);
    setError("");
    try {
      await galleryApi.saveLoraFolders(draft);
      onSaved();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog title="LoRA 设置" wide onClose={() => { if (!saving) onClose(); }} footer={<>
      <button type="button" disabled={saving} onClick={onClose}>取消</button>
      <button type="button" className="ui-btn--solid" disabled={saving || !draft || fields.some(([key]) => !draft[key].trim())}
        onClick={() => void save()}>{saving ? "正在检查目录…" : "保存目录"}</button>
    </>}>
      <p>本机新建工作区使用以下目录。已有工作区沿用各自保存的路径。</p>
      {draft ? fields.map(([key, label, hint]) => (
        <PathField key={key} label={label} value={draft[key]} hint={hint} disabled={saving}
          onChange={(value) => setDraft({ ...draft, [key]: value })} />
      )) : !error ? <p role="status">正在读取目录…</p> : null}
      {error ? <p role="alert" className="ui-error">{error}</p> : null}
    </Dialog>
  );
}
