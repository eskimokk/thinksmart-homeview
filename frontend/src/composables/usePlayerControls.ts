import { computed } from "vue";
import { useAppStore } from "../stores/app";

export function formatClockDuration(sec?: number, emptyLabel = "00:00"): string {
  if (sec === undefined || sec === null || (emptyLabel !== "00:00" && sec <= 0)) return emptyLabel;
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

export function formatPlayCount(count?: number): string {
  if (!count) return "";
  if (count >= 100000000) return `${(count / 100000000).toFixed(1)}亿`;
  if (count >= 10000) return `${(count / 10000).toFixed(1)}万`;
  return String(count);
}

export function usePlayerControls() {
  const store = useAppStore();

  const progressPct = computed(() => {
    if (!store.music.duration || store.music.duration <= 0) return 0;
    return Math.min(100, Math.max(0, (store.music.position / store.music.duration) * 100));
  });

  const playModeLabel = computed(() =>
    store.playMode === "single" ? "单曲循环" : store.playMode === "shuffle" ? "随机播放" : "列表循环",
  );

  function handleProgressBarSeek(event: MouseEvent) {
    const target = event.currentTarget as HTMLElement;
    const rect = target.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    store.seekPosition(ratio * (store.music.duration || 1));
  }

  return {
    progressPct,
    playModeLabel,
    handleProgressBarSeek,
    formatClockDuration,
    formatPlayCount,
  };
}
