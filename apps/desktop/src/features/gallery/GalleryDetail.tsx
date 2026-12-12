import { useId, useState } from "react";
import { AssetInspectorHeader, type PreviewControls } from "./AssetInspectorHeader";
import {
  type GalleryAssetDetail,
  type GalleryPrompt,
  type GalleryPrompts,
  type JsonObject
} from "./galleryApi";
import {
  METADATA_FORMAT_LABELS,
  TAG_CATEGORY_LABELS,
  contentRatingLabel,
  formatProbability,
  groupTags,
  promptOverride,
  promptSourceLabel,
  rootSourceLabel,
  withPromptOverride,
  type AssetDraft,
  type GalleryMode,
  type PromptField,
  type PromptFormat
} from "./galleryDomain";
import { IconAlert, IconCheck, IconCopy, IconStar } from "../../ui/icons";
import { GalleryBreakdown } from "./GalleryBreakdown";
import { GalleryControls } from "./GalleryControls";
import { GalleryAiReview } from "../ai-review/GalleryAiReview";

const SECTIONS = { organize: "整理", prompts: "提示词", details: "详情" };
export type DetailSection = keyof typeof SECTIONS;

type Props = {
  section: DetailSection;
  onSection: (tab: DetailSection) => void;
  preview: PreviewControls;
  format: PromptFormat;
  onFormat: (format: PromptFormat) => void;
  asset: GalleryAssetDetail;
  prompts: GalleryPrompts | null;
  promptError: string | null;
  draft: AssetDraft;
  dirty: boolean;
  saving: boolean;
  saveError: string | null;
  mode: GalleryMode;
  collections: string[];
  obscured: boolean;
  onDraftChange: (draft: AssetDraft) => void;
  onSave: () => void;
  onRevert: () => void;
  /** Changes when background jobs advance, so generated control maps show up. */
  refreshKey: number;
  onMessage: (message: string) => void;
};

const FORMAT_LABELS: Record<PromptFormat, string> = { noobai: "NoobAI", anima: "Anima" };

function SourceBadge({ source }: { source: string }) {
  const meta = promptSourceLabel(source);
  return <span className={`gal-src gal-src--${meta.tone}`}>{meta.label}</span>;
}

function KeyValues({ value, empty }: { value: JsonObject | undefined; empty: string }) {
  const entries = Object.entries(value ?? {}).filter(
    ([, item]) => item !== null && item !== undefined && item !== ""
  );
  if (!entries.length) return <p className="gal-muted">{empty}</p>;
  return (
    <dl className="gal-kv">
      {entries.map(([key, item]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{typeof item === "object" ? JSON.stringify(item) : String(item)}</dd>
        </div>
      ))}
    </dl>
  );
}

function PromptEditor({
  label,
  prompt,
  field,
  format,
  draft,
  onDraftChange,
  onCopy
}: {
  label: string;
  prompt: GalleryPrompt | null;
  field: PromptField;
  format: PromptFormat;
  draft: AssetDraft;
  onDraftChange: (draft: AssetDraft) => void;
  onCopy: (text: string, what: string) => void;
}) {
  const override = promptOverride(draft.userEdits, format, field);
  const auto = prompt ? (field === "positive" ? prompt.positive : prompt.negative) : "";
  const value = override ?? auto;
  const source =
    override !== undefined
      ? "user"
      : prompt
        ? field === "positive"
          ? prompt.source
          : prompt.negativeSource
        : "none";

  return (
    <div className="gal-prompt">
      <div className="gal-prompt__head">
        <span className="gal-prompt__label">{label}</span>
        <SourceBadge source={source} />
        <span className="gal-prompt__spacer" />
        {override !== undefined ? (
          <button
            type="button"
            className="ui-btn--ghost ui-btn--sm"
            title="恢复自动生成的提示词"
            onClick={() =>
              onDraftChange({
                ...draft,
                userEdits: withPromptOverride(draft.userEdits, format, field, undefined)
              })
            }
          >
            恢复自动
          </button>
        ) : null}
        <button
          type="button"
          className="ui-btn--ghost ui-btn--icon ui-btn--sm"
          title={`Copy ${label.toLowerCase()} prompt`}
          aria-label={`Copy ${label.toLowerCase()} prompt`}
          onClick={() => onCopy(value, `${label.toLowerCase()} prompt`)}
          disabled={!value}
        >
          <IconCopy size={13} />
        </button>
      </div>
      <textarea
        className="gal-prompt__text"
        aria-label={label}
        value={value}
        spellCheck={false}
        rows={field === "positive" ? 5 : 3}
        placeholder={prompt ? "暂无内容" : "正在生成预览…"}
        onChange={(event) =>
          onDraftChange({
            ...draft,
            userEdits: withPromptOverride(draft.userEdits, format, field, event.target.value)
          })
        }
      />
    </div>
  );
}

export function GalleryDetail({
  asset,
  prompts,
  promptError,
  draft,
  dirty,
  saving,
  saveError,
  mode,
  collections,
  obscured,
  section,
  onSection,
  preview,
  format,
  onFormat,
  onDraftChange,
  onSave,
  onRevert,
  refreshKey,
  onMessage
}: Props) {
  const { onCopy } = preview;
  const collectionList = useId();
  const [aiOpened, setAiOpened] = useState(false);
  const prompt = prompts ? prompts[format] : null;
  const metadata = asset.metadata;
  const tagGroups = section === "prompts" && prompts ? groupTags(prompts.tags) : [];
  const recommendations = prompt?.recommendations;
  const originalParameters = metadata?.source === "metadata" ? metadata.parameters : undefined;

  return (
    <aside className="sb-inspector asset-inspector" aria-label="Image details"
      data-explorer-gallery={asset.id} data-explorer-gallery-root={preview.rootId} data-explorer-path={asset.path}>
      <AssetInspectorHeader {...preview} id={asset.id} filename={asset.filename} path={asset.path}
        missing={asset.missing} obscured={obscured}
        facts={`${asset.width} × ${asset.height} · ${asset.format.toUpperCase()}`} />
      <div className="sb-inspector__tabs" role="group" aria-label="图片属性">
        {(Object.keys(SECTIONS) as DetailSection[]).map((key) => (
          <button key={key} type="button" aria-pressed={section === key} onClick={() => onSection(key)}>
            {SECTIONS[key]}
          </button>
        ))}
      </div>
      <div className="sb-inspector__body" hidden={section !== "organize"}>
        <section className="asset-editor">
          <label className="gal-field">
            <span>描述</span>
            <textarea aria-label="Saved caption draft" placeholder="输入图像描述…" rows={3} value={draft.caption ?? ""}
              onChange={(event) => onDraftChange({ ...draft, caption: event.target.value })} />
          </label>
          <div className="asset-editor__row">
            <span>评分</span>
            <div className="gal-stars gal-stars--lg" role="radiogroup" aria-label="Rating">
              {[1, 2, 3, 4, 5].map((value) => (
                <button type="button" key={value} role="radio" aria-label={`${value} 星`}
                  aria-checked={draft.rating === value}
                  className={`gal-stars__star${value <= draft.rating ? " is-on" : ""}`}
                  onClick={() => onDraftChange({ ...draft, rating: draft.rating === value ? 0 : value })}
                  title={`${value} 星 · 再次点击清除`}>
                  <IconStar size={18} />
                </button>
              ))}
            </div>
          </div>
          <label className="asset-editor__row">
            <span>收藏集</span>
            <input list={collectionList} value={draft.collection} placeholder="未分类"
              onChange={(event) => onDraftChange({ ...draft, collection: event.target.value })} />
            <datalist id={collectionList}>
              {collections.map((name) => <option key={name} value={name} />)}
            </datalist>
          </label>
          <label className="gal-field">
            <span>个人标签</span>
            <input value={draft.personalTags} placeholder="输入标签，用逗号分隔"
              onChange={(event) => onDraftChange({ ...draft, personalTags: event.target.value })} />
          </label>
          <label className="gal-field">
            <span>备注</span>
            <textarea rows={2} value={draft.notes} placeholder="添加备注…"
              onChange={(event) => onDraftChange({ ...draft, notes: event.target.value })} />
          </label>
          <details className="asset-ai" onToggle={(event) => { if (event.currentTarget.open) setAiOpened(true); }}>
            <summary>AI 描述与标签审核</summary>
            {aiOpened ? <GalleryAiReview asset={asset} draft={draft} onDraftChange={onDraftChange} /> : null}
          </details>
        </section>
      </div>
      {section === "prompts" ? <div key="prompts" className="sb-inspector__body">
        <section className="gal-section">
          <div className="gal-section__head">
            <h3 className="gal-section__title">提示词格式</h3>
            <div className="ui-seg" role="tablist" aria-label="Prompt format">
              {(Object.keys(FORMAT_LABELS) as PromptFormat[]).map((key) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={format === key}
                  onClick={() => onFormat(key)}
                >
                  {FORMAT_LABELS[key]}
                </button>
              ))}
            </div>
          </div>
          {promptError ? <div className="ui-error">Preview failed: {promptError}</div> : null}
          <PromptEditor
            label="正向提示词"
            prompt={prompt}
            field="positive"
            format={format}
            draft={draft}
            onDraftChange={onDraftChange}
            onCopy={onCopy}
          />
          <PromptEditor
            label="负向提示词"
            prompt={prompt}
            field="negative"
            format={format}
            draft={draft}
            onDraftChange={onDraftChange}
            onCopy={onCopy}
          />
          {mode === "train" && promptOverride(draft.userEdits, format, "positive") !== undefined ? (
            <p className="gal-warn">
              <IconAlert size={14} />
              正向提示词将按手动编辑的内容导出，跳过自动训练规则。
            </p>
          ) : null}
          <div className="gal-params">
            <div>
              <h4>原始参数</h4>
              <KeyValues value={originalParameters} empty="—" />
            </div>
            <div>
              <h4>建议参数</h4>
              <KeyValues value={recommendations} empty="—" />
            </div>
          </div>
          {originalParameters && Object.keys(originalParameters).length ? (
            <button
              type="button"
              className="ui-btn--sm"
              onClick={() =>
                onCopy(
                  Object.entries(originalParameters)
                    .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`)
                    .join(", "),
                  "original parameters"
                )
              }
            >
              <IconCopy size={13} /> 复制原始参数
            </button>
          ) : null}
        </section>

        {prompts?.warnings.length ? (
          <section className="gal-section">
            <h3 className="gal-section__title">待复核</h3>
            <ul className="gal-warn-list">
              {prompts.warnings.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          </section>
        ) : null}

        <section className="gal-section">
          <h3 className="gal-section__title">标签</h3>
          {tagGroups.length ? (
            tagGroups.map((group) => (
              <div key={group.category} className="gal-tags">
                <span className="gal-tags__cat">{TAG_CATEGORY_LABELS[group.category] ?? group.category}</span>
                <div className="gal-tags__list">
                  {group.tags.map((tag) => {
                    const probability = formatProbability(tag.probability);
                    const strength = tag.probability ?? 1;
                    return (
                      <span
                        key={`${tag.category}:${tag.name}`}
                        className={`gal-tag${tag.selected ? "" : " is-dropped"}${tag.metadata ? " is-meta" : ""}`}
                        style={{ ["--p" as string]: String(Math.max(0.15, Math.min(1, strength))) }}
                        title={[
                          tag.selected ? "Used" : "Below threshold, not used",
                          `Source: ${promptSourceLabel(tag.source).label}`,
                          ...Object.entries(tag.probabilities ?? {}).map(
                            ([model, value]) => `${model}: ${Math.round(value * 100)}%`
                          )
                        ].join("\n")}
                      >
                        {tag.name}
                        {probability ? <em>{probability}</em> : <em className="gal-tag__meta">metadata</em>}
                      </span>
                    );
                  })}
                </div>
              </div>
            ))
          ) : (
            <p className="gal-muted">{prompts ? "暂无标签" : "Loading…"}</p>
          )}
        </section>

      </div> : null}
      {section === "details" ? <div key="details" className="sb-inspector__body">
        <section className="gal-section">
          <h3 className="gal-section__title">文件信息</h3>
          <dl className="gal-kv">
            <div><dt>路径</dt><dd>{asset.path}</dd></div>
            <div><dt>来源</dt><dd>{asset.source ? rootSourceLabel(asset.source) : "—"}</dd></div>
            <div><dt>内容分级</dt><dd>{contentRatingLabel(asset.contentRating)}</dd></div>
          </dl>
        </section>
        <GalleryBreakdown assetId={asset.id} filename={asset.filename} onCopy={onCopy} />
        <GalleryControls assetId={asset.id} refreshKey={refreshKey} onMessage={onMessage} />

        <section className="gal-section">
          <h3 className="gal-section__title">原始元数据</h3>
          <dl className="gal-kv">
            <div>
              <dt>格式</dt>
              <dd>{METADATA_FORMAT_LABELS[metadata?.format ?? "none"] ?? metadata?.format}</dd>
            </div>
            {metadata?.model ? (
              <div>
                <dt>模型</dt>
                <dd>{metadata.model}</dd>
              </div>
            ) : null}
            {metadata?.loras?.length ? (
              <div>
                <dt>LoRA</dt>
                <dd>
                  {metadata.loras
                    .map(
                      (lora) =>
                        `${String(lora.name ?? lora.path ?? "?")}${lora.weight !== undefined ? `:${String(lora.weight)}` : ""}`
                    )
                    .join(", ")}
                </dd>
              </div>
            ) : null}
          </dl>
          {metadata?.warnings?.length ? (
            <ul className="gal-warn-list">
              {metadata.warnings.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          ) : null}
          {metadata?.raw && Object.keys(metadata.raw).length ? (
            <details className="gal-raw">
              <summary>原始数据</summary>
              <pre>{JSON.stringify(metadata.raw, null, 2)}</pre>
            </details>
          ) : null}
        </section>
      </div> : null}
      {saveError ? <p role="alert" className="asset-save-error">{saveError}</p> : null}
      <footer className="sb-inspector__footer">
        <span className="asset-save-state" role="status">
          {!dirty && !saving && !saveError ? <IconCheck size={15} /> : null}
          {saving ? "保存中…" : saveError ? "保存失败" : dirty ? "有未保存的修改" : "已保存"}
        </span>
        <button type="button" onClick={onRevert} disabled={!dirty || saving} title="撤销未保存的修改">撤销</button>
        <button type="button" className="ui-btn--solid" onClick={onSave} disabled={!dirty || saving}
          title="保存修改 (Ctrl+S)" aria-keyshortcuts="Control+s">保存</button>
      </footer>
    </aside>
  );
}
