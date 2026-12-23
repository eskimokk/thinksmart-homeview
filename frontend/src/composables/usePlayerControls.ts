import { computed, ref } from "vue";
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
  const seekPreview = ref<number | null>(null);
  const positionForDisplay = computed(() => seekPreview.value ?? store.displayPosition);

  const progressPct = computed(() => {
    if (!store.music.duration || store.music.duration <= 0) return 0;
    return Math.min(100, Math.max(0, (positionForDisplay.value / store.music.duration) * 100));
  });

  const playModeLabel = computed(() =>
    store.playMode === "single" ? "单曲循环" : store.playMode === "shuffle" ? "随机播放" : "列表循环",
  );

  function previewSeek(event: Event) {
    seekPreview.value = (event.currentTarget as HTMLInputElement).valueAsNumber;
  }

  function commitSeek(event: Event) {
    void store.seekPosition((event.currentTarget as HTMLInputElement).valueAsNumber);
    seekPreview.value = null;
  }

  function cancelSeek() {
    seekPreview.value = null;
  }

  return {
    progressPct,
    playModeLabel,
    positionForDisplay,
    previewSeek,
    commitSeek,
    cancelSeek,
    formatClockDuration,
    formatPlayCount,
  };
}
