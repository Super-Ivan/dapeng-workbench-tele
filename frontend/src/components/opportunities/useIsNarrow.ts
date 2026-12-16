import { useEffect, useState } from "react";

/**
 * 窄屏断点（Tailwind `md` 对齐）。
 *
 * 小于它时，看板**整体换成**「按阶段纵向分组列表」—— 不是同一套 DOM 的 CSS 降级，
 * 而是两种结构、两种交互（横向 6 列 vs 纵向 6 组），因此必须由 JS 断点决定渲染哪一套；
 * 用 `hidden md:flex` 双份渲染会让两套卡片同时挂载，历史数据多时白白翻倍 DOM。
 */
export const NARROW_MEDIA_QUERY = "(max-width: 767px)";

/**
 * 是否处于窄屏（手机）区间。
 *
 * 初始值用 `matchMedia` **同步求值**，而不是先 `false` 再在 effect 里修正 ——
 * 后者会让手机先闪一帧横向看板再跳成列表。
 */
export function useIsNarrow(): boolean {
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== "undefined" && window.matchMedia(NARROW_MEDIA_QUERY).matches,
  );

  useEffect(() => {
    const mql = window.matchMedia(NARROW_MEDIA_QUERY);
    const sync = () => setIsNarrow(mql.matches);
    // 订阅后再对齐一次：首次求值到 effect 之间，窗口可能已经被拉伸/旋转过
    sync();
    mql.addEventListener("change", sync);
    return () => mql.removeEventListener("change", sync);
  }, []);

  return isNarrow;
}
