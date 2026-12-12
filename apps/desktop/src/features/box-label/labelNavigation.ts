/** Shared navigation barrier for image labels; failed saves retain the current draft. */
const guards = new Map<symbol, () => Promise<boolean>>();
let pending: Promise<boolean> | null = null;

export function registerLabelNavigationGuard(guard: () => Promise<boolean>) {
  const key = Symbol();
  guards.set(key, guard);
  return () => {
    guards.delete(key);
  };
}

export function beforeLabelNavigation(): Promise<boolean> {
  if (pending) return pending;
  pending = (async () => {
    for (const guard of guards.values()) if (!(await guard())) return false;
    return true;
  })()
    .catch(() => false)
    .finally(() => {
      pending = null;
    });
  return pending;
}

export async function saveBeforeNavigate(save: () => Promise<boolean>, navigate: () => void) {
  if (!(await save())) return false;
  navigate();
  return true;
}

/** Navigate within the current filtered image list, without wrapping or changing review state. */
export function unreviewedNavigation<T extends { basename: string }>(
  entries: readonly T[],
  currentName: string | undefined,
  isReviewed: (name: string) => boolean
) {
  const currentIndex = entries.findIndex(({ basename }) => basename === currentName);
  let reviewed = 0;
  let previous: string | undefined;
  let next: string | undefined;
  entries.forEach(({ basename }, index) => {
    if (isReviewed(basename)) { reviewed++; return; }
    if (index < currentIndex) previous = basename;
    if (index > currentIndex && next === undefined) next = basename;
  });
  return { reviewed, total: entries.length, previous, next };
}
