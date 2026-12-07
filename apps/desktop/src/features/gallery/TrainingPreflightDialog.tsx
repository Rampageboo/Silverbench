import { useEffect, useRef, useState } from "react";
import { Dialog } from "./GalleryDialogs";
import { galleryApi, type PromptOptions, type TrainingPreflightResult, type TrainingSplitOptions } from "./galleryApi";
import { errorText } from "./useGallery";

const DISTRIBUTIONS: Record<string, string> = {
  versions: "渲染版本", framing: "景别", details: "特写部位", views: "机位", actions: "动作",
  expressions: "表情", backgrounds: "背景", lighting: "光照", outfits: "服装", triggers: "触发词", tags: "高频标签"
};

export function TrainingPreflightDialog({ ids, rootId, options, split, onSplitChange, onClose }: {
  ids: string[];
  rootId?: string;
  options: PromptOptions;
  split: TrainingSplitOptions;
  onSplitChange: (split: TrainingSplitOptions) => void;
  onClose: () => void;
}) {
  const request = useRef<AbortController>();
  const [result, setResult] = useState<TrainingPreflightResult>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => () => request.current?.abort(), []);

  async function run() {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    setResult(undefined);
    try {
      setResult(await galleryApi.trainingPreflight({ ids, rootId, options, ...split }, controller.signal));
    } catch (error) {
      if (!controller.signal.aborted) setError(errorText(error));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <Dialog title="训练前检查" wide onClose={onClose} footer={
      <>
        <button type="button" onClick={onClose}>关闭</button>
        <button type="button" className="ui-btn--solid" onClick={() => void run()}
          disabled={busy || (!ids.length && !rootId) || !split.splitSeed.trim()}>
          {busy ? "检查中…" : "检查图集"}
        </button>
      </>
    }>
      <div className="ui-field-row">
        <label className="ui-field">
          <span className="ui-field__label">验证集比例（%）</span>
          <input type="number" min={0} max={50} step={1} value={Math.round(split.validationFraction * 100)}
            disabled={busy} onChange={(event) => {
              setResult(undefined);
              onSplitChange({ ...split, validationFraction: Math.max(0, Math.min(50, Number(event.target.value))) / 100 });
            }} />
        </label>
        <label className="ui-field">
          <span className="ui-field__label">划分种子</span>
          <input maxLength={100} value={split.splitSeed} disabled={busy} onChange={(event) => {
            setResult(undefined);
            onSplitChange({ ...split, splitSeed: event.target.value });
          }} />
        </label>
      </div>
      {busy ? <p role="status">正在检查图文配对、模型校验值和相似镜头…</p> : null}
      {error ? <p role="alert" className="ui-error">{error}</p> : null}
      {result ? (
        <div className="lora-review">
          <h3>{result.ready} / {result.total} 张可导出</h3>
          {result.modelCheckError ? <p className="gal-warn">{result.modelCheckError}</p> :
            Object.entries(result.models).map(([model, count]) => <p key={model}>{model} · {count} 张校验通过</p>)}
          {result.modelFingerprints ? <details>
            <summary>权重和词表校验值</summary>
            <ul>{Object.entries(result.modelFingerprints).map(([model, hashes]) => <li key={model}>{model}
              <p>权重 SHA-256 <code>{hashes.modelSha256}</code></p>
              <p>词表 SHA-256 <code>{hashes.tagsSha256}</code></p>
            </li>)}</ul>
          </details> : null}
          {result.splitError ? <p className="gal-warn">{result.splitError}</p> : null}
          {Object.keys(result.split).length ? <p>按动作组划分 · 训练 {result.split.train ?? 0} 张 · 验证 {result.split.validation ?? 0} 张</p> : null}
          {result.findings.length ? <details open>
            <summary>{result.findings.length} 张待处理</summary>
            <ul>{result.findings.map((item) => <li key={item.id}><strong>{item.filename}</strong>
              <ul>{item.issues.map((issue) => <li key={issue}>{issue}</li>)}</ul></li>)}</ul>
          </details> : null}
          {Object.entries(result.distributions).map(([key, values]) => (
            <details key={key}>
              <summary>{DISTRIBUTIONS[key] ?? key}</summary>
              <ul>{Object.entries(values).map(([label, count]) => <li key={label}>{label} · {count}</li>)}</ul>
            </details>
          ))}
          {result.similarCount ? <details>
            <summary>近重复建议 · {result.similarCount} 对</summary>
            <ul>{result.similar.map(({ first, second }) => <li key={`${first}:${second}`}>{first} ↔ {second}</li>)}</ul>
          </details> : null}
          {Object.keys(result.anomalies).length ? <details>
            <summary>模型标签与渲染事实冲突</summary>
            <ul>{Object.entries(result.anomalies).map(([name, count]) => <li key={name}>{name} · {count} 张</li>)}</ul>
          </details> : null}
          {result.hints.map((hint) => <p key={hint}>{hint}</p>)}
        </div>
      ) : null}
    </Dialog>
  );
}
