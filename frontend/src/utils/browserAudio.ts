import type { MusicState, PlayMode } from "../api/client";

export interface BrowserAudioCallbacks {
  getMpvAvailable: () => boolean;
  getPlayMode: () => PlayMode;
  onProgress: (position: number, duration?: number) => void;
  onAdvance: () => void;
  onError: (message: string) => void;
}

export class BrowserAudioFallback {
  private audio: HTMLAudioElement | null = null;
  private lastUrl = "";
  private readonly cb: BrowserAudioCallbacks;

  constructor(callbacks: BrowserAudioCallbacks) {
    this.cb = callbacks;
  }

  ensure(): HTMLAudioElement {
    if (!this.audio) {
      const el = new Audio();
      el.preload = "auto";
      el.addEventListener("timeupdate", () => {
        if (!this.cb.getMpvAvailable()) {
          const pos = Number(el.currentTime.toFixed(1));
          const dur = Number.isFinite(el.duration) && el.duration > 0 ? Number(el.duration.toFixed(1)) : undefined;
          this.cb.onProgress(pos, dur);
        }
      });
      el.addEventListener("ended", () => {
        if (this.cb.getPlayMode() === "single") {
          el.currentTime = 0;
          void el.play().catch(() => {});
        } else {
          this.cb.onAdvance();
        }
      });
      el.addEventListener("error", () => {
        if (!this.cb.getMpvAvailable() && this.lastUrl) {
          this.cb.onError("浏览器音频解码或网络加载失败，请重试或切换歌曲");
        }
      });
      this.audio = el;
    }
    return this.audio;
  }

  sync(state: MusicState): void {
    if (state.mpv_available || !state.stream_url) {
      this.audio?.pause();
      return;
    }
    const el = this.ensure();
    if (this.lastUrl !== state.stream_url) {
      this.lastUrl = state.stream_url;
      el.src = state.stream_url;
    }
    if (state.is_playing) {
      if (el.paused) {
        void el.play().catch((err) => {
          this.cb.onError(
            `浏览器阻止自动播放或音频加载失败：${err instanceof Error ? err.message : "请再次点击播放按钮"}`,
          );
        });
      }
    } else {
      el.pause();
    }
  }

  seek(seconds: number): void {
    if (this.audio && !this.cb.getMpvAvailable()) {
      this.audio.currentTime = seconds;
    }
  }
}
