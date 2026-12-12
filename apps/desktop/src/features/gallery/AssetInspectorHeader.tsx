import { IconChevronDown, IconCopy, IconExpand, IconEyeOff, IconGallery } from "../../ui/icons";
import { galleryImageUrl } from "./galleryApi";

export type PreviewControls = {
  rootId?: string;
  collapsed: boolean;
  onCollapse: () => void;
  onOpenImage: () => void;
  onReveal: () => void;
  onCopy: (text: string, what: string) => void;
};

type Props = PreviewControls & {
  id: string;
  filename: string;
  path?: string;
  facts: string;
  missing: boolean;
  obscured: boolean;
};

export function AssetInspectorHeader({
  id, filename, path, facts, missing, obscured, collapsed, onCollapse, onReveal, onOpenImage, onCopy, rootId
}: Props) {
  const action = obscured ? "显示图片" : "查看原图";
  const toggle = collapsed ? "展开预览" : "收起预览";
  return (
    <header className="asset-head" data-explorer-gallery={id} data-explorer-path={path} data-explorer-gallery-root={rootId}>
      <div className="asset-head__row">
        <IconGallery size={19} />
        <div className="asset-head__meta">
          <h2 title={filename}>{filename}</h2>
          <div>
            <span title={facts}>{facts}</span>
            {path ? (
              <button type="button" className="ui-btn--ghost ui-btn--icon ui-btn--sm"
                title={`复制路径 · ${path}`} aria-label="复制文件路径" onClick={() => onCopy(path, "file path")}>
                <IconCopy size={14} />
              </button>
            ) : null}
          </div>
        </div>
        {missing ? <span className="asset-head__offline">原图离线</span> : (
          <>
            <button type="button" className="ui-btn--ghost ui-btn--icon" aria-expanded={!collapsed}
              title={toggle} aria-label={toggle} onClick={onCollapse}>
              <IconChevronDown size={17} />
            </button>
            <button type="button" className="ui-btn--ghost ui-btn--icon" aria-label={action} title={action}
              onClick={obscured ? onReveal : onOpenImage}>
              {obscured ? <IconEyeOff size={18} /> : <IconExpand size={19} />}
            </button>
          </>
        )}
      </div>
      {!collapsed && !missing ? (
        <button className="gal-detail__preview" type="button" onClick={obscured ? onReveal : onOpenImage}
          title={action} aria-label={`${action} · ${filename}`}>
          <img src={galleryImageUrl(id)} alt="" decoding="async" className={obscured ? "is-obscured" : undefined} draggable={false} />
          {obscured ? <span className="gal-tile__veil"><IconEyeOff size={18} />点击显示图片</span> : null}
        </button>
      ) : null}
    </header>
  );
}
