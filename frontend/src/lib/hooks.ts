import { useEffect, useRef, useState } from "react";

/**
 * 防抖。用于搜索框 —— 不防抖的话「海洋生物」四个字会打 4 次请求。
 *
 * 返回的是「延迟后的值」而不是包装过的回调：这样调用方仍按普通受控输入写，
 * 心智负担最小，也避免每次渲染产生新函数导致下游 useQuery key 抖动。
 */
export function useDebounced<T>(value: T, delay = 250): T {
  const [debounced, setDebounced] = useState(value);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);

  return debounced;
}

/**
 * 记录上一次的值。用于「进入编辑页时把接口数据填进表单，但之后不再覆盖用户输入」。
 */
export function usePrevious<T>(value: T): T | undefined {
  const ref = useRef<T | undefined>(undefined);
  useEffect(() => {
    ref.current = value;
  }, [value]);
  return ref.current;
}
