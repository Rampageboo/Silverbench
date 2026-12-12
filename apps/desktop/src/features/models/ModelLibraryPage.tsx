import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { callJson } from "../../api";
import { useRevealInExplorer } from "../../components/ExplorerMenu";
import { useToast } from "../../components/useToast";
import { useRunWithConfirm } from "../../components/workbench/useRunWithConfirm";
import { errMessage } from "../../lib/errors";
import { IconCheck, IconClose, IconCube, IconFolder, IconPlus, IconRefresh, IconSearch, IconStar } from "../../ui/icons";
import { fileName } from "../../workspace/layout";
import { useVirtualGrid } from "../image-pool/virtualGrid";
import {
  coverUrl, fileSize, filterModels, INITIAL_FILTERS, request, splitTags,
  type Catalog, type Edit, type Filters, type ModelItem, type Order
} from "./modelLibrary";
import "./models.css";

type Draft = { tags: string[]; pending: string; notes: string };
const emptyCatalog: Catalog = { roots: [], items: [], scanning: false };

function ModelCover({ item, large = false }: { item: ModelItem; large?: boolean }) {
  const [failed, setFailed] = useState("");
  const url = coverUrl(item);
  return (
    <span className="models-cover">
      {item.preview && failed !== url ? (
        <img loading="lazy" decoding="async" alt={item.filename} src={url} onError={() => setFailed(url)} />
      ) : (
        <span className="models-cover__fallback">
          <IconCube size={large ? 50 : 36} />
          {large ? "暂无预览，可在模型旁放置同名 PNG 或 JPG" : item.format.toUpperCase()}
        </span>
      )}
    </span>
  );
}

function Favorite({ item, disabled, onToggle }: { item: ModelItem; disabled: boolean; onToggle: () => void }) {
  const title = item.favorite ? "取消收藏" : "添加收藏";
  return (
    <button type="button" className="ui-btn--ghost ui-btn--icon models-star" aria-label={`${title} · ${item.filename}`}
      title={title} aria-pressed={item.favorite} disabled={disabled} onClick={onToggle}>
      <IconStar size={17} />
    </button>
  );
}

export function ModelLibraryPage({ active, onReady }: { active: boolean; onReady?: () => void }) {
  const [catalog, setCatalog] = useState<Catalog>(emptyCatalog);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [filters, setFilters] = useState<Filters>(INITIAL_FILTERS);
  const [focusId, setFocusId] = useState("");
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [previewEpoch, setPreviewEpoch] = useState(0);
  const requestEpoch = useRef(0);
  const search = useRef<HTMLInputElement>(null);
  const reveal = useRevealInExplorer();
  const { showToast } = useToast();
  const confirm = useRunWithConfirm();
  const { items, roots, scanning } = catalog;
  const root = roots.find((entry) => entry.id === filters.root);
  const deferredFilters = useDeferredValue(filters);
  const shown = useMemo(() => filterModels(items, deferredFilters), [items, deferredFilters]);
  const formats = useMemo(() => [...new Set(items.map((item) => item.format))].sort(), [items]);
  const selectedIndex = Math.max(0, shown.findIndex((item) => item.id === focusId));
  const selected = shown[selectedIndex];
  const draft = selected && drafts[selected.id];
  const tags = draft?.tags ?? selected?.tags ?? [];
  const pending = draft?.pending ?? "";
  const notes = draft?.notes ?? selected?.notes ?? "";
  const dirty = Boolean(selected && draft && (pending.trim() || tags.join("\n") !== selected.tags.join("\n") || notes !== selected.notes));
  const { grid, containerRef, scrollToIndex, scrollToTop } = useVirtualGrid({
    itemCount: shown.length, minColumnWidth: 184, gap: 10, aspectRatio: 0.8, rowExtra: 52,
    paddingX: 28, paddingTop: 2, overscanRows: 2
  });

  useEffect(() => { onReady?.(); }, [onReady]);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function refresh(checkScan = false) {
      const epoch = requestEpoch.current;
      try {
        if (checkScan) {
          const state = await request<{ scanning: boolean }>("/scan", "GET", undefined, controller.signal);
          if (controller.signal.aborted) return;
          if (state.scanning) {
            timer = window.setTimeout(() => void refresh(true), 1250);
            return;
          }
        }
        const next = await request<Catalog>("", "GET", undefined, controller.signal);
        if (controller.signal.aborted) return;
        if (epoch === requestEpoch.current) {
          setCatalog(next);
          setLoaded(true);
          setError("");
          if (!next.scanning) setPreviewEpoch((value) => value + 1);
        }
        if (next.scanning || epoch !== requestEpoch.current) timer = window.setTimeout(() => void refresh(next.scanning), 1250);
      } catch (failure) {
        if (!controller.signal.aborted) {
          setError(errMessage(failure));
          setLoaded(true);
        }
      }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [active, revision]);

  const filter = useCallback((patch: Partial<Filters>) => {
    setFilters((current) => ({ ...current, ...patch }));
    setFocusId("");
    scrollToTop();
  }, [scrollToTop]);

  async function changeCatalog(action: "add" | "scan" | "remove") {
    if (busy || scanning) return;
    setBusy(true);
    try {
      if (action === "add") {
        // Ask the backend picker so the selected root is also authorized for this session.
        const path = await callJson<string>("chooseDirectory", ["选择 3D 模型目录"]);
        if (!path) return;
        await request("/roots", "POST", { path });
        filter(INITIAL_FILTERS);
      } else if (action === "scan") {
        await request("/scan", "POST", root ? { rootId: root.id } : {});
      } else if (root) {
        await request(`/roots/${root.id}`, "DELETE");
        filter(INITIAL_FILTERS);
      }
      setRevision((value) => value + 1);
    } catch (failure) {
      showToast(errMessage(failure), { variant: "error" });
    } finally {
      setBusy(false);
    }
  }

  function discard(id: string) {
    setDrafts((current) => {
      const next = { ...current };
      delete next[id];
      return next;
    });
  }

  async function update(item: ModelItem, patch: Edit) {
    if (busy) return;
    setBusy(true);
    try {
      const next = await request<ModelItem>(`/items/${item.id}`, "PATCH", patch);
      requestEpoch.current += 1;
      setCatalog((current) => ({
        ...current, items: current.items.map((entry) => entry.id === item.id ? next : entry)
      }));
      if (patch.tags) {
        discard(item.id);
      }
    } catch (failure) {
      showToast(errMessage(failure), { variant: "error" });
    } finally {
      setBusy(false);
    }
  }

  function save() {
    if (!selected || !dirty) return;
    const parsed = splitTags([...tags, pending].join(","));
    if (parsed.length > 64 || parsed.some((tag) => tag.length > 80)) {
      showToast("每个模型最多 64 个标签，每个标签最多 80 个字符。", { variant: "error" });
      return;
    }
    void update(selected, { tags: parsed, notes });
  }

  function edit(patch: Partial<Draft>) {
    if (!selected) return;
    setDrafts((current) => ({
      ...current, [selected.id]: { ...(current[selected.id] ?? { tags, notes, pending }), ...patch }
    }));
  }

  function enterTags(value: string, commit = false) {
    const parts = value.split(/[,，、\n]/);
    const tail = commit ? "" : parts.pop() ?? "";
    edit({ tags: splitTags([...tags, ...parts].join(",")), pending: tail });
  }

  function move(index: number) {
    const next = Math.min(Math.max(0, index), shown.length - 1);
    if (next < 0) return;
    setFocusId(shown[next].id);
    scrollToIndex(next);
  }

  const unavailable = roots.filter((entry) => entry.error && (!root || entry === root));
  const disabled = busy || scanning;
  const hasFilters = Boolean(filters.query || filters.format || filters.favorites || filters.root);
  return (
    <main className="models-page" aria-label="3D 模型库" onKeyDown={(event) => {
      if (event.isDefaultPrevented() || event.nativeEvent.isComposing) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        save();
      } else if (event.key === "/" && !(event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement)) {
        event.preventDefault();
        search.current?.focus();
      }
    }}>
      <header className="models-toolbar">
        <h1><IconCube size={21} />模型库</h1>
        <span role="status">{scanning ? "扫描中…" : loaded ? `${shown.length} 个模型` : "读取中…"}</span>
        <label className="models-search">
          <IconSearch size={16} />
          <input ref={search} type="search" value={filters.query} placeholder="搜索名称、路径、标签" aria-label="搜索模型"
            onChange={(event) => filter({ query: event.target.value })} />
        </label>
        <button type="button" disabled={disabled || !roots.length} onClick={() => void changeCatalog("scan")}
          title={root ? `重新扫描 ${root.path}` : "重新扫描全部目录"}><IconRefresh />重新扫描</button>
        <button type="button" className="ui-btn--solid" disabled={disabled} onClick={() => void changeCatalog("add")}>
          <IconPlus />添加目录
        </button>
      </header>
      <div className="models-content">
        <section className="models-browser">
          <div className="models-filters">
            <select aria-label="模型目录" value={filters.root} title={root?.path ?? "所有目录"}
              data-explorer-model-root={root?.id} data-explorer-path={root?.path}
              onChange={(event) => filter({ root: event.target.value })}>
              <option value="">所有目录</option>
              {roots.map((entry) => (
                <option key={entry.id} value={entry.id} title={entry.path}>{fileName(entry.path)} · {entry.count}</option>
              ))}
            </select>
            <select aria-label="模型格式" value={filters.format} onChange={(event) => filter({ format: event.target.value })}>
              <option value="">全部格式</option>
              {formats.map((key) => <option key={key} value={key}>{key.toUpperCase()}</option>)}
            </select>
            <button type="button" aria-pressed={filters.favorites} onClick={() => filter({ favorites: !filters.favorites })}>
              <IconStar size={15} />收藏
            </button>
            <select aria-label="模型排序" value={filters.order} onChange={(event) => filter({ order: event.target.value as Order })}>
              <option value="modified">最近修改</option><option value="name">文件名</option><option value="size">文件大小</option>
            </select>
          </div>
          {root ? <div className="models-root" data-explorer-model-root={root.id} data-explorer-path={root.path}>
            <IconFolder /><span title={root.path}>{root.path}</span>
            <button className="ui-btn--ghost ui-btn--sm" type="button" disabled={disabled}
              onClick={() => void confirm({ title: "从模型库移除目录", message: `仅移除本机索引，保留磁盘上的原文件和本机标签。\n${root.path}`,
                confirmLabel: "移除目录", cancelLabel: "取消" }, () => changeCatalog("remove"))}>移除目录</button>
          </div> : null}
          {error ? <div className="models-warning" role="alert">{error}
            <button type="button" onClick={() => setRevision((value) => value + 1)}>重试</button>
          </div> : null}
          {unavailable.length ? <details className="models-warning">
            <summary>{unavailable.length} 个目录扫描失败，保留上次索引</summary>
            {unavailable.map((entry) => <p key={entry.id}>{entry.path} · {entry.error}</p>)}
          </details> : null}
          <div className="models-scroll" ref={containerRef} role="group" aria-label="模型列表" tabIndex={0}
            onKeyDown={(event) => {
              const steps: Record<string, number> = { ArrowDown: grid.columns, ArrowUp: -grid.columns, ArrowRight: 1, ArrowLeft: -1 };
              if (event.key in steps) {
                event.preventDefault();
                move(selectedIndex + steps[event.key]);
                event.currentTarget.focus({ preventScroll: true });
              } else if (event.key === "Enter" && event.target === event.currentTarget && selected) {
                void reveal({ modelId: selected.id });
              }
            }}>
            {shown.length ? <div className="models-plane" style={{ height: grid.totalHeight }}>
              <div className="models-grid" style={{
                transform: `translateY(${grid.startRow * grid.rowStride}px)`,
                gridTemplateColumns: `repeat(${grid.columns}, minmax(0, 1fr))`, gridAutoRows: grid.cellHeight
              }}>
                {shown.slice(grid.startIndex, grid.endIndex).map((item) => (
                  <article className="models-tile" data-active={selected?.id === item.id} key={item.id}
                    data-explorer-model={item.id} data-explorer-path={item.path}>
                    <button type="button" className="models-select" aria-pressed={selected?.id === item.id}
                      title={item.path} aria-label={item.filename} onClick={() => setFocusId(item.id)}>
                      <ModelCover key={previewEpoch} item={item} />
                      <span className="models-caption"><strong>{item.filename}</strong><small>{fileSize(item.size)}</small></span>
                    </button>
                    <Favorite item={item} disabled={busy} onToggle={() => void update(item, { favorite: !item.favorite })} />
                  </article>
                ))}
              </div>
            </div> : (
              <div className="models-empty">
                <IconCube size={42} />
                <strong>{!loaded || scanning ? "正在读取模型…" : !roots.length ? "添加你的模型目录" : "没有匹配的模型"}</strong>
                {!roots.length ? <p>点击右上角「添加目录」，浏览本机或 NAS 中的 .blend、FBX、OBJ、GLB 等文件。原文件留在原处。</p>
                  : hasFilters ? <button type="button" onClick={() => filter(INITIAL_FILTERS)}>清除筛选</button> : null}
              </div>
            )}
          </div>
        </section>
        {selected ? (
          <aside className="sb-inspector models-inspector" aria-label="模型详情"
            data-explorer-model={selected.id} data-explorer-path={selected.path}>
            <div className="sb-inspector__body" key={selected.id}>
              <header><IconCube size={20} /><h2 title={selected.filename}>{selected.filename}</h2>
                <Favorite item={selected} disabled={busy} onToggle={() => void update(selected, { favorite: !selected.favorite })} />
              </header>
              <ModelCover key={previewEpoch} item={selected} large />
              <dl>
                <dt>格式</dt><dd>.{selected.format}</dd>
                <dt>大小</dt><dd>{fileSize(selected.size)}</dd>
                <dt>修改时间</dt><dd>{new Date(selected.modified * 1000).toLocaleString("zh-CN", { hour12: false })}</dd>
                <dt>位置</dt><dd className="models-location" title={selected.path}>{selected.path}</dd>
              </dl>
              <button type="button" className="models-reveal" onClick={() => void reveal({ modelId: selected.id })}>
                <IconFolder size={17} /> Open in File Explorer
              </button>
              <div className="models-edit">
                <label htmlFor="model-tags">标签</label>
                <div className="models-tags">
                  {tags.map((tag, index) => (
                    <button type="button" className="ui-btn--sm" disabled={busy} key={tag} title={`移除标签 ${tag}`}
                      onClick={() => edit({ tags: tags.filter((_, i) => i !== index) })}>{tag}<IconClose size={12} /></button>
                  ))}
                  <input id="model-tags" placeholder={tags.length ? "" : "标签用逗号分隔"} disabled={busy} value={pending}
                    onChange={(event) => enterTags(event.target.value)}
                    onBlur={() => { if (pending) enterTags(pending, true); }}
                    onKeyDown={(event) => {
                      if (event.nativeEvent.isComposing) return;
                      if (event.key === "Enter") { event.preventDefault(); enterTags(pending, true); }
                      if (event.key === "Backspace" && !pending) edit({ tags: tags.slice(0, -1) });
                    }} />
                </div>
                <label htmlFor="model-notes">备注</label>
                <textarea id="model-notes" rows={3} maxLength={8192} placeholder="记录版本、用途或注意事项…" disabled={busy}
                  value={notes} onChange={(event) => edit({ notes: event.target.value })} />
              </div>
            </div>
            <footer className="sb-inspector__footer">
              <span>{dirty ? "未保存" : <><IconCheck size={15} />本机索引</>}</span>
              <button type="button" disabled={!dirty || busy} onClick={() => discard(selected.id)}>撤销</button>
              <button type="button" className="ui-btn--solid" disabled={!dirty || busy} onClick={save}>保存</button>
            </footer>
          </aside>
        ) : null}
      </div>
    </main>
  );
}
