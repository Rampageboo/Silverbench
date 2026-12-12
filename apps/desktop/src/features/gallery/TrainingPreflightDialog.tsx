import { useEffect, useMemo, useRef, useState } from "react";
import { Dialog } from "./GalleryDialogs";
import { galleryApi, type PromptOptions, type TrainingPreflightResult, type TrainingSplitOptions } from "./galleryApi";
import { errorText } from "./useGallery";

const DISTRIBUTIONS: Record<string, string> = {
  versions: "渲染版本", framing: "景别", details: "特写部位", views: "机位", actions: "动作",
  expressions: "表情", backgrounds: "背景", lighting: "光照", outfits: "服装", triggers: "触发词", tags: "高频标签"
};

const FINDINGS_PER_PAGE = 25;

function saveReport(result: TrainingPreflightResult, split: TrainingSplitOptions) {
  const report = JSON.stringify({ ...split, ...result }, null, 2);
  const url = URL.createObjectURL(new Blob([report], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "silverbench-preflight.json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function TrainingPreflightDialog({ ids, rootId, options, split, onSplitChange, onSelect, onClose }: {
  ids: string[];
  rootId?: string;
  options: PromptOptions;
  split: TrainingSplitOptions;
  onSplitChange: (split: TrainingSplitOptions) => void;
  onSelect: (ids: string[]) => void;
  onClose: () => void;
}) {
  const request = useRef<AbortController>();
  const [result, setResult] = useState<TrainingPreflightResult>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const matches = useMemo(() => {
    const search = query.trim().toLowerCase();
    const findings = result?.findings ?? [];
    return search ? findings.filter(({ filename, issues }) =>
      filename.toLowerCase().includes(search) || issues.some((issue) => issue.toLowerCase().includes(search))
    ) : findings;
  }, [result, query]);
  const start = page * FINDINGS_PER_PAGE;
  useEffect(() => () => request.current?.abort(), []);

  async function run() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    setResult(undefined);
    setQuery("");
    setPage(0);
    try {
      const next = await galleryApi.trainingPreflight({ ids, rootId, options, ...split }, controller.signal);
      if (!controller.signal.aborted) setResult(next);
    } catch (error) {
      if (!controller.signal.aborted) setError(errorText(error));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <Dialog title="训练前检查" wide onClose={onClose} footer={
      <>
        {result ? <button type="button" onClick={() => saveReport(result, split)}>下载检查报告</button> : null}
        <button type="button" onClick={onClose}>关闭</button>
        <button type="button" className="ui-btn--solid" onClick={() => void run()}
          disabled={busy || (!ids.length && !rootId) || !split.splitSeed.trim()}>
          {busy ? "检查中…" : "检查图集"}
        </button>
      </>
    }>
      <p className="gal-muted">{ids.length ? `只检查已选的 ${ids.length} 张图片` : "检查整个图集，包括当前筛选隐藏的图片"}</p>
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
          <h3 role="status">{result.ready} / {result.total} 张通过单图检查</h3>
          {result.selectionError ? <p className="gal-warn">{result.selectionError}</p> : null}
          {result.readyIds?.length ? <button type="button" className="ui-btn--sm"
            onClick={() => onSelect(result.readyIds!)}>只选通过的 {result.ready} 张</button> : null}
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
            <div className="gal-job__actions">
              <input type="search" placeholder="按文件名或问题筛选" aria-label="筛选待处理图片" value={query}
                onChange={(event) => { setQuery(event.target.value); setPage(0); }} />
              <button type="button" className="ui-btn--sm" disabled={!matches.length}
                onClick={() => onSelect(matches.map((item) => item.id))}>选中匹配的 {matches.length} 张</button>
            </div>
            {matches.length > FINDINGS_PER_PAGE ? <div className="gal-job__actions">
              <button type="button" disabled={!page} onClick={() => setPage(page - 1)}>上一页</button>
              <span>{start + 1}–{Math.min(matches.length, start + FINDINGS_PER_PAGE)} / {matches.length}</span>
              <button type="button" disabled={start + FINDINGS_PER_PAGE >= matches.length} onClick={() => setPage(page + 1)}>下一页</button>
            </div> : null}
            <ul>{matches.slice(start, start + FINDINGS_PER_PAGE).map((item) => <li key={item.id}><strong>{item.filename}</strong>
              <ul>{item.issues.map((issue) => <li key={issue}>{issue}</li>)}</ul></li>)}</ul>
          </details> : null}
          {Object.entries(result.distributions).map(([key, values]) => (
            <details key={key}>
              <summary>{DISTRIBUTIONS[key] ?? key}</summary>
              <ul>{Object.entries(values).map(([label, count]) => <li key={label}>{label} · {count}</li>)}</ul>
            </details>
          ))}
          {result.similarCount ? <details>
            <summary>近重复建议 · {result.similarCount} 对{result.similar.length < result.similarCount ? `（列出前 ${result.similar.length} 对）` : ""}</summary>
            <ul>{result.similar.map(({ first, second }, index) => <li key={index}>{first} ↔ {second}</li>)}</ul>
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
