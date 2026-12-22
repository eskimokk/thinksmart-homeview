<script setup lang="ts">
import { ref } from "vue";
import { Disc3, LogOut, QrCode } from "lucide-vue-next";
import { apiPost, requireOperationSuccess, type OperationResult, type AppConfig } from "../../api/client";
import NetEaseQrPanel from "../NetEaseQrPanel.vue";
import { useAppStore } from "../../stores/app";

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
    <div class="glass-card-strong flex flex-wrap items-center justify-between gap-4 rounded-2xl p-4">
      <div class="flex items-center gap-3.5">
        <img
          v-if="store.music.logged_in && store.music.user?.avatar_url"
          :src="store.music.user.avatar_url"
          alt=""
          class="h-12 w-12 rounded-full object-cover"
        />
        <div
          v-else
          class="flex h-12 w-12 items-center justify-center rounded-full bg-[#fc3d49]/20 text-[#fc3d49]"
        >
          <Disc3 :size="24" />
        </div>
        <div>
          <p class="font-semibold text-[var(--text-primary)]">
            {{ store.music.logged_in && store.music.user ? store.music.user.nickname : "未登录网易云音乐账号" }}
          </p>
          <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
            {{
              store.music.logged_in
                ? "已持久化登录会话（重启自动保持）"
                : "扫码登录后可同步每日推荐、个人歌单与 VIP 高音质音源"
            }}
          </p>
        </div>
      </div>

      <div class="flex items-center gap-2">
        <button
          v-if="!store.music.logged_in"
          type="button"
          @click="showInlineQr = !showInlineQr"
          class="flex h-10 items-center gap-1.5 rounded-xl bg-[#fc3d49] px-4 text-xs font-semibold text-white active:scale-95"
        >
          <QrCode :size="14" />
          <span>{{ showInlineQr ? "收起二维码" : "扫码登录" }}</span>
        </button>
        <button
          v-else
          type="button"
          @click="store.activeTab = 'music'"
          class="flex h-10 items-center gap-1.5 rounded-xl bg-[#fc3d49] px-4 text-xs font-semibold text-white active:scale-95"
        >
          <Disc3 :size="14" />
          <span>前往音乐页</span>
        </button>
        <button
          v-if="store.music.logged_in"
          type="button"
          @click="logoutNetEase"
          class="glass-card flex h-10 items-center gap-1.5 rounded-xl px-4 text-xs text-[var(--text-secondary)]"
        >
          <LogOut :size="14" />
          <span>退出登录</span>
        </button>
      </div>
    </div>

    <NetEaseQrPanel
      v-if="showInlineQr && !store.music.logged_in"
      return-label="完成并同步歌单"
      @done="showInlineQr = false; emit('notify', '网易云音乐登录成功，歌单已同步')"
    />

    <div class="space-y-4 border-t border-[var(--border-subtle)] pt-5">
      <div>
        <div class="flex justify-between">
          <span class="text-[var(--text-secondary)]">语音唤醒时自动压低音乐音量（Audio Ducking）</span>
          <span class="tabular-clock font-medium text-[var(--text-primary)]">{{ draft.music.duck_volume }}%</span>
        </div>
        <input
          v-model.number="draft.music.duck_volume"
          type="range"
          min="0"
          max="60"
          class="mt-2 w-full accent-[#fc3d49]"
        />
      </div>

      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">mpv 默认音频输出设备（Linux）</span>
          <input
            v-model="draft.music.audio_device"
            placeholder="pipewire"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
        <label class="space-y-1">
          <span class="text-xs text-[var(--text-secondary)]">mpv IPC Socket 路径</span>
          <input
            v-model="draft.music.mpv_socket"
            placeholder="/tmp/thinksmart-mpv.sock"
            class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
          />
        </label>
      </div>

      <div class="glass-card rounded-2xl px-4 py-3 text-xs text-[var(--text-secondary)]">
        当前播放引擎状态：
        <span class="font-medium text-[var(--text-primary)]">
          {{ store.music.mpv_available ? "本机 mpv IPC 就绪" : "本机未检测到 mpv（已启用浏览器音频回退）" }}
        </span>
        · pyncm 接口：
        <span class="font-medium text-[var(--text-primary)]">
          {{ store.music.netease_available ? "已加载" : "未安装" }}
        </span>
      </div>
    </div>
  </div>
</template>
