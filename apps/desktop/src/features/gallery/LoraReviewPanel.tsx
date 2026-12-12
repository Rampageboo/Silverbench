import { useEffect, useState } from "react";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { AssetInspectorHeader, type PreviewControls } from "./AssetInspectorHeader";
import { galleryApi, type GalleryAsset, type LoraReviewEvidence, type LoraReviewFlag, type LoraReviewKind, type PromptOptions } from "./galleryApi";
import { formatProbability, shouldObscure } from "./galleryDomain";
import { errorText } from "./useGallery";

export const REVIEW_LABELS: Record<LoraReviewKind, string> = { "fix-tags": "需改标签", rerender: "需补渲" };

const REVIEW_TABS = { flags: "复核", captions: "训练文本", scores: "模型分数" };
export type ReviewSection = keyof typeof REVIEW_TABS;

export function LoraReviewPanel({
  id, rootId, revision, options, revealAll, onChange, item, preview, section, onSection
}: {
  id: string;
  item?: Pick<GalleryAsset, "filename" | "width" | "height" | "format" | "path"> | null;
  preview: PreviewControls;
  section: ReviewSection;
  onSection: (key: ReviewSection) => void;
  rootId?: string;
  revision: number;
  options: PromptOptions;
  revealAll: boolean;
  onChange: () => void;
}) {
  const [evidence, setEvidence] = useState<LoraReviewEvidence | null>(null);
  const [scoreQuery, setScoreQuery] = useState("");
  const query = useDebouncedValue(scoreQuery.trim(), 250);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);


  useEffect(() => {
    const controller = new AbortController();
    galleryApi.loraReviewEvidence(id, { rootId, scoreQuery: query, options }, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          setEvidence(result);
          setError("");
        }
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(errorText(failure));
      });
    return () => controller.abort();
  }, [id, rootId, query, options, revision]);

  async function update(kind: LoraReviewKind, flag?: LoraReviewFlag) {
    setBusy(true);
    setError("");
    try {
      const result = flag ? await galleryApi.resolveLoraReview(id, flag) : await galleryApi.flagLoraReview(id, kind, reason.trim());
      setEvidence((current) => current ? { ...current, flags: result.flags } : current);
      if (!flag) setReason("");
      onChange();
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  if (!evidence) {
    return <aside className="gal-detail gal-detail--empty"><div className="ui-empty-state" role={error ? "alert" : "status"}>
      {error || "正在读取审核证据…"}
    </div></aside>;
  }
  const obscured = shouldObscure(evidence.contentRating, revealAll);
  const shot = evidence.original;
  return (
    <aside className="sb-inspector asset-inspector" aria-label="LoRA 审核详情"
      data-explorer-gallery={id} data-explorer-gallery-root={rootId} data-explorer-path={item?.path}>
      <AssetInspectorHeader {...preview} id={id} filename={evidence.filename} path={item?.path}
        missing={evidence.missing} obscured={obscured}
        facts={item ? `${item.width} × ${item.height} · ${item.format.toUpperCase()}` : (shot.action || "LoRA")} />
      <div className="sb-inspector__tabs" role="group" aria-label="审核视图">
        {(Object.keys(REVIEW_TABS) as ReviewSection[]).map((key) => (
          <button key={key} type="button" aria-pressed={section === key} onClick={() => onSection(key)}>
            {REVIEW_TABS[key]}{key === "flags" && evidence.flags.length ? ` (${evidence.flags.length})` : ""}
          </button>
        ))}
      </div>
      <div className="sb-inspector__body lora-review" key={section}>
        {error ? <p className="asset-save-error" role="alert">{error}</p> : null}
        {section === "flags" ? <>
        <section className="gal-section">
          <h3 className="gal-section__title">审核标记</h3>
          {evidence.flags.length ? evidence.flags.map((flag) => (
            <div className="lora-review__flag" key={flag.kind}>
              <strong>{REVIEW_LABELS[flag.kind]} · {flag.source === "mcp" ? "MCP" : "界面"}</strong>
              <p>{flag.reason}</p>
              <button className="ui-btn--sm" type="button" disabled={busy} onClick={() => void update(flag.kind, flag)}>
                标为已处理
              </button>
            </div>
          )) : <p className="gal-muted">暂无待处理标记</p>}
          <label className="gal-field">
            <span>标记原因</span>
            <textarea value={reason} disabled={busy} placeholder="记录需要修改或补渲的原因…" maxLength={1500} rows={3} onChange={(event) => setReason(event.target.value)} />
          </label>
        </section>
        <section className="gal-section">
          <h3 className="gal-section__title">原始标签</h3>
          {shot.action ? <p className="gal-muted">{shot.action}{shot.frame == null ? "" : ` · 第 ${shot.frame} 帧`}</p> : null}
          {shot.caption ? <p>{shot.caption}</p> : <p className="gal-muted">没有可读取的原始标签</p>}
          {shot.tags.length ? <p>{shot.tags.join(" · ")}</p> : null}
          {Object.entries(shot.parts).map(([part, shown]) => <span className="gal-tag" key={part}>{part} · {shown ? "显示" : "隐藏"}</span>)}
        </section>
        </> : section === "captions" ? <section className="gal-section">
          <h3 className="gal-section__title">训练 Caption</h3>
          {(["noobai", "anima"] as const).map((format) => (
            <label className="gal-field" key={format}>
              <span>{format === "noobai" ? "NoobAI" : "Anima"}</span>
              <textarea rows={3} readOnly value={evidence.captions[format]} />
              {evidence.trainingIssues?.[format]?.length ? <span className="gal-warn">{evidence.trainingIssues[format].join(" · ")}</span> : null}
            </label>
          ))}
        </section> : <section className="gal-section">
          <h3 className="gal-section__title">WD / PixAI 分数</h3>
          <label className="gal-field"><span>搜索标签</span>
            <input value={scoreQuery} maxLength={100} onChange={(event) => setScoreQuery(event.target.value)} />
          </label>
          {evidence.models.length ? evidence.models.map((model) => (
            <div className="lora-review__model" key={model.modelId}>
              <strong>{model.modelId}</strong>
              <p className="gal-muted">显示 {model.scores.length} / {model.matched} · 全部 {model.total}</p>
              <ul className="lora-review__scores">
                {model.scores.map((tag) => (
                  <li key={`${tag.category}:${tag.name}`}>
                    <span>{tag.name} <small>{tag.category}{tag.selected ? " · 已选入" : ""}</small></span>
                    <span>{formatProbability(tag.probability)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )) : <p className="gal-muted">这张图暂无模型分数。</p>}
        </section>}
      </div>
      {section === "flags" ? (
        <footer className="sb-inspector__footer asset-flag-actions">
          {(["fix-tags", "rerender"] as const).map((kind) => (
            <button key={kind} type="button" disabled={busy || !reason.trim()}
              onClick={() => void update(kind)}>{REVIEW_LABELS[kind]}</button>
          ))}
        </footer>
      ) : null}
    </aside>
  );
}
