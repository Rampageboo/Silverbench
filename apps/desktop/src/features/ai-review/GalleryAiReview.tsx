import { useEffect, useRef, useState } from "react";
import { AiControls, type AiOptions } from "./AiControls";
import { aiRequest, correctedTags, type AiRecord, type AiResult } from "./aiApi";
import { ReviewHistoryPicker } from "./ReviewHistoryPicker";
import { useReviewHistory } from "./reviewHistory";
import type { GalleryAssetDetail } from "../gallery/galleryApi";
import { parsePersonalTags, type AssetDraft } from "../gallery/galleryDomain";

export function GalleryAiReview({
  asset,
  draft,
  onDraftChange
}: {
  asset: GalleryAssetDetail;
  draft: AssetDraft;
  onDraftChange: (draft: AssetDraft) => void;
}) {
  const history = useReviewHistory({ assetId: asset.id });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [caption, setCaption] = useState("");
  const [addTags, setAddTags] = useState("");
  const [removeTags, setRemoveTags] = useState<string[]>([]);
  const [message, setMessage] = useState("");
  const selected = history.selected;
  const remember = history.remember;
  const selectedResult = selected?.record.result;
  const result = selectedResult?.review_status !== "rejected" ? selectedResult : undefined;
  const previousAssetChange = useRef(asset.modifiedAt);
  useEffect(() => {
    setCaption(result?.caption ?? "");
    setAddTags(result?.tags?.join(", ") ?? "");
    setRemoveTags([]);
  }, [result]);
  useEffect(() => {
    if (previousAssetChange.current === asset.modifiedAt) return;
    previousAssetChange.current = asset.modifiedAt;
    if (!selected?.id) return;
    const controller = new AbortController();
    aiRequest<AiRecord>(`/requests/${selected.id}`, undefined, controller.signal)
      .then((row) => { if (!controller.signal.aborted) remember(row, false); })
      .catch(() => {}); // The history remains available if metadata has not synchronized yet.
    return () => controller.abort();
  }, [asset.modifiedAt, remember, selected?.id]);
  async function run(options: AiOptions) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const next = await aiRequest<AiResult>("/caption", {
        ...options,
        asset_id: asset.id,
        batch_id: "desktop-gallery"
      });
      if (next.reason || !next.id || next.caption === undefined) {
        throw new Error(next.reason || "No caption returned.");
      }
      remember(await aiRequest<AiRecord>(`/requests/${next.id}`));
    } catch (error) {
      setError(String(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="ai-review" aria-label="AI caption review">
      <h3>AI caption & tag review</h3>
      <p>Suggestions stay separate from metadata. Edit them, then apply to your draft and Save changes.</p>
      <ReviewHistoryPicker history={history} busy={busy} />
      <AiControls busy={busy || !history.ready} onRun={run} />
      {selectedResult?.review_status === "rejected" ? <p>This saved suggestion was rejected.</p> : null}
      {error ? (
        <p role="alert" className="ui-error">
          {error}
        </p>
      ) : null}
      {result ? (
        <div className="ai-proposal">
          <p>
            {result.provider} · {result.review_status} · estimated $
            {selected?.charged.toFixed(6) ?? "unknown"}
          </p>
          <label>
            Suggested caption
            <textarea
              className="ai-caption-edit"
              aria-label="Suggested caption"
              value={caption}
              onChange={(event) => setCaption(event.target.value)}
            />
          </label>
          <label>
            Suggested tags
            <input
              aria-label="Suggested tags"
              value={addTags}
              onChange={(event) => setAddTags(event.target.value)}
            />
          </label>
          {result.remove_tags?.length ? (
            <div>
              <p>Review proposed tag removals (none selected automatically):</p>
              {result.remove_tags.map((tag) => (
                <label className="ai-check" key={tag}>
                  <input
                    type="checkbox"
                    checked={removeTags.includes(tag)}
                    onChange={(event) =>
                      setRemoveTags((current) =>
                        event.target.checked ? [...current, tag] : current.filter((value) => value !== tag)
                      )
                    }
                  />
                  Remove “{tag}”
                </label>
              ))}
            </div>
          ) : null}
          <p>{result.uncertainty}</p>
          <div className="ai-actions">
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                onDraftChange({
                  ...draft,
                  aiRequestId: result.id,
                  caption,
                  personalTags: correctedTags(
                    parsePersonalTags(draft.personalTags),
                    parsePersonalTags(addTags),
                    removeTags
                  ).join(", ")
                });
                setMessage("Applied to draft. Save to persist, or Discard to undo.");
              }}
            >
              Apply suggestions to draft
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setBusy(true);
                setError("");
                void aiRequest<AiRecord>(`/requests/${result.id}/caption-decision`, { decision: "rejected" })
                  .then((row) => {
                    remember(row);
                    setMessage("Suggestions rejected. Your saved caption and tags are unchanged.");
                  })
                  .catch((error) => setError(String(error)))
                  .finally(() => setBusy(false));
              }}
            >
              Reject suggestions
            </button>
          </div>
        </div>
      ) : null}
      {message ? <p role="status">{message}</p> : null}
    </section>
  );
}
