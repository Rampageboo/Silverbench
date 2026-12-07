import { useEffect, useState } from "react";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { galleryApi, galleryImageUrl, type LoraReviewEvidence, type LoraReviewFlag, type LoraReviewKind, type PromptOptions } from "./galleryApi";
import { formatProbability, shouldObscure } from "./galleryDomain";
import { errorText } from "./useGallery";

export const REVIEW_LABELS: Record<LoraReviewKind, string> = { "fix-tags": "需改标签", rerender: "需补渲" };

export function LoraReviewPanel({
  id, rootId, revision, options, revealAll, onChange
}: {
  id: string;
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
  const [revealed, setRevealed] = useState(false);
  const [expanded, setExpanded] = useState(false);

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
  const obscured = shouldObscure(evidence.contentRating, revealAll) && !revealed;
  const shot = evidence.original;
  return (
    <aside className="gal-detail" aria-label="LoRA 审核详情">
      <div className="gal-detail__scroll lora-review">
        <header className="gal-section">
          <h2 className="lora-review__filename">{evidence.filename}</h2>
          {obscured ? <button type="button" onClick={() => setRevealed(true)}>显示图片</button> :
            evidence.missing ? <p className="gal-muted">原图离线</p> :
              <button className="lora-review__image" type="button" aria-label={expanded ? "缩小原图" : "放大原图"}
                onClick={() => setExpanded((value) => !value)}>
                <img className={expanded ? "is-expanded" : undefined} src={galleryImageUrl(id, true)} alt={evidence.filename} />
              </button>}
        </header>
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
            <textarea value={reason} maxLength={1500} rows={2} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="gal-job__actions">
            {(["fix-tags", "rerender"] as const).map((kind) => (
              <button key={kind} className="ui-btn--sm" type="button" disabled={busy || !reason.trim()}
                onClick={() => void update(kind)}>{REVIEW_LABELS[kind]}</button>
            ))}
          </div>
          {error ? <p className="ui-error" role="alert">{error}</p> : null}
        </section>
        <section className="gal-section">
          <h3 className="gal-section__title">原始标签</h3>
          {shot.action ? <p className="gal-muted">{shot.action}{shot.frame == null ? "" : ` · 第 ${shot.frame} 帧`}</p> : null}
          {shot.caption ? <p>{shot.caption}</p> : <p className="gal-muted">没有可读取的原始标签</p>}
          {shot.tags.length ? <p>{shot.tags.join(" · ")}</p> : null}
          {Object.entries(shot.parts).map(([part, shown]) => <span className="gal-tag" key={part}>{part} · {shown ? "显示" : "隐藏"}</span>)}
        </section>
        <section className="gal-section">
          <h3 className="gal-section__title">训练 Caption</h3>
          {(["noobai", "anima"] as const).map((format) => (
            <label className="gal-field" key={format}>
              <span>{format === "noobai" ? "NoobAI" : "Anima"}</span>
              <textarea rows={3} readOnly value={evidence.captions[format]} />
              {evidence.trainingIssues?.[format]?.length ? <span className="gal-warn">{evidence.trainingIssues[format].join(" · ")}</span> : null}
            </label>
          ))}
        </section>
        <section className="gal-section">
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
        </section>
      </div>
    </aside>
  );
}
