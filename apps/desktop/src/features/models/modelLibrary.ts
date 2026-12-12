import { API_BASE_URL } from "../../api";

export type ModelRoot = { id: string; path: string; count: number; error?: string | null };
export type ModelItem = {
  id: string;
  rootId: string;
  path: string;
  relativePath: string;
  filename: string;
  format: string;
  size: number;
  modified: number;
  favorite: boolean;
  tags: string[];
  notes: string;
  preview: boolean;
};
export type Catalog = { roots: ModelRoot[]; items: ModelItem[]; scanning: boolean };
export type Edit = Partial<Pick<ModelItem, "favorite" | "tags" | "notes">>;
export type Order = "modified" | "name" | "size";
export type Filters = { root: string; query: string; format: string; favorites: boolean; order: Order };
export const INITIAL_FILTERS: Filters = { root: "", query: "", format: "", favorites: false, order: "modified" };
const prefix = `${API_BASE_URL}/api/model-library`;

export async function request<T>(path = "", method = "GET", body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(prefix + path, {
    method, signal, cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await res.json();
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `模型库请求失败 · HTTP ${res.status}`);
  return data;
}

export function coverUrl(item: ModelItem) {
  return `${prefix}/items/${encodeURIComponent(item.id)}/preview?optional=true&v=${item.modified}`;
}

export function fileSize(size: number) {
  const index = Math.max(0, Math.min(4, Math.floor(Math.log(Math.max(1, size)) / Math.log(1024))));
  return `${(size / 1024 ** index).toFixed(index ? 1 : 0)} ${["B", "KB", "MB", "GB", "TB"][index]}`;
}

const byName = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });
export function filterModels(items: ModelItem[], { root, format, favorites, query, order }: Filters) {
  const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  const matches = items.filter((item) => {
    if ((root && root !== item.rootId) || (format && item.format !== format) || (favorites && !item.favorite)) return false;
    if (!words.length) return true;
    const text = [item.path, ...item.tags, item.notes].join("\n").toLowerCase();
    return words.every((word) => text.includes(word));
  });
  return matches.sort((a, b) => {
    const difference = order === "modified" ? b.modified - a.modified : order === "size" ? b.size - a.size : 0;
    return difference || byName.compare(a.filename, b.filename) || byName.compare(a.path, b.path);
  });
}

export function splitTags(text: string) {
  return Array.from(new Set(text.split(/[,，、\n]/).map((tag) => tag.trim()).filter(Boolean)));
}
