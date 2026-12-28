<script setup lang="ts">
import { ref } from "vue";
import { ChevronRight, Disc3, LogOut, QrCode } from "lucide-vue-next";
import { apiPost, requireOperationSuccess, type OperationResult, type AppConfig } from "../../api/client";
import NetEaseQrPanel from "../NetEaseQrPanel.vue";
import { useAppStore } from "../../stores/app";
import { coverThumbnail } from "../../utils/coverThumbnail";

defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();
const showInlineQr = ref(false);

async function logoutNetEase() {
  try {
    requireOperationSuccess(await apiPost<OperationResult>("/api/music/logout"), "退出登录失败");
    await store.refreshMusic();
    emit("notify", "已退出网易云音乐登录");
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "退出登录失败");
  }
}
</script>

<template>
  <div class="space-y-6 text-sm">
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">账号状态</h3>
      <div class="surface-group flex flex-wrap items-center justify-between gap-4 rounded-[22px] p-4">
        <div class="flex items-center gap-3.5">
          <img
            v-if="store.music.logged_in && store.music.user?.avatar_url"
            :src="coverThumbnail(store.music.user.avatar_url, 96)"
            alt=""
            class="h-12 w-12 rounded-full object-cover"
          />
          <div
            v-else
            class="flex h-12 w-12 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[var(--accent-text)]"
          >
            <Disc3 :size="24" />
          </div>
          <div>
            <p class="font-semibold text-[var(--text-primary)]">
              {{ store.music.logged_in && store.music.user ? store.music.user.nickname : "未登录网易云音乐" }}
            </p>
            <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
              {{
                store.music.logged_in
                  ? "会话已持久化，重启自动保持登录"
                  : "扫码登录后同步每日推荐、个人歌单与高音质音源"
              }}
            </p>
          </div>
        </div>

        <div class="flex items-center gap-2">
          <button
            v-if="!store.music.logged_in"
            type="button"
            @click="showInlineQr = !showInlineQr"
            class="flex h-10 items-center gap-1.5 rounded-full bg-[var(--accent-fill)] px-4 text-xs font-semibold text-white active:scale-95"
          >
            <QrCode :size="14" />
            <span>{{ showInlineQr ? "收起二维码" : "扫码登录" }}</span>
          </button>
          <button
            v-else
            type="button"
            @click="store.activeTab = 'music'"
            class="flex h-10 items-center gap-1.5 rounded-full bg-[var(--accent-fill)] px-4 text-xs font-semibold text-white active:scale-95"
          >
            <Disc3 :size="14" />
            <span>前往音乐</span>
          </button>
          <button
            v-if="store.music.logged_in"
            type="button"
            @click="logoutNetEase"
            class="surface-field flex h-10 items-center gap-1.5 rounded-full px-4 text-xs text-[var(--text-secondary)]"
          >
            <LogOut :size="14" />
            <span>退出</span>
          </button>
        </div>
      </div>
    </section>

    <NetEaseQrPanel
      v-if="showInlineQr && !store.music.logged_in"
      return-label="完成并同步歌单"
      @done="showInlineQr = false; emit('notify', '网易云音乐登录成功，歌单已同步')"
    />

    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">播放联动</h3>
      <div class="surface-group rounded-[22px] px-4 py-3.5">
        <div class="flex justify-between">
          <span class="font-medium text-[var(--text-primary)]">语音唤醒时音乐避让音量</span>
          <span class="tabular-clock font-semibold text-[var(--text-primary)]">{{ draft.music.duck_volume }}%</span>
        </div>
        <input
          v-model.number="draft.music.duck_volume"
          type="range"
          min="0"
          max="60"
          class="mt-2 h-8 w-full cursor-pointer accent-[var(--accent-fill)]"
        />
      </div>
    </section>

    <!-- Progressive Disclosure: mpv / pyncm diagnostics -->
    <details class="surface-group group rounded-[22px] px-4 py-3">
      <summary class="flex cursor-pointer list-none items-center justify-between text-xs font-medium text-[var(--text-secondary)]">
        <span>播放引擎与高级路径</span>
        <ChevronRight :size="16" class="transition-transform group-open:rotate-90" />
      </summary>
      <div class="mt-3 space-y-3 border-t border-[var(--separator)] pt-3">
        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">mpv 默认音频设备</span>
            <input
              v-model="draft.music.audio_device"
              placeholder="pipewire"
              class="surface-field h-11 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">mpv IPC Socket 路径</span>
            <input
              v-model="draft.music.mpv_socket"
              placeholder="/tmp/thinksmart-mpv.sock"
              class="surface-field h-11 w-full rounded-xl px-3 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
        </div>
        <p class="text-xs text-[var(--text-muted)]">
          播放引擎：{{ store.music.mpv_available ? "mpv IPC 就绪" : "浏览器音频回退" }} ·
          pyncm：{{ store.music.netease_available ? "已加载" : "未安装" }}
        </p>
      </div>
    </details>
  </div>
</template>
