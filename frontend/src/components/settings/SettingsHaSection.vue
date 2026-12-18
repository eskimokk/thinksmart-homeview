<script setup lang="ts">
import { RefreshCw } from "lucide-vue-next";
import type { AppConfig } from "../../api/client";
import { useAppStore } from "../../stores/app";

defineProps<{ draft: AppConfig }>();
const haEntitiesText = defineModel<string>("haEntitiesText", { required: true });
const store = useAppStore();
</script>

<template>
  <div class="space-y-5 text-sm">
    <label class="flex cursor-pointer items-center gap-2.5 font-semibold text-[var(--text-primary)]">
      <input v-model="draft.home_assistant.enabled" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
      <span>启用 Home Assistant 卡片（关闭或未配置时，待机页自动隐藏右侧区）</span>
    </label>

    <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <label class="space-y-1">
        <span class="text-xs text-[var(--text-secondary)]">Home Assistant 地址 (URL)</span>
        <input
          v-model="draft.home_assistant.url"
          placeholder="http://homeassistant.local:8123"
          class="glass-card h-11 w-full rounded-xl px-3 outline-none"
        />
      </label>
      <label class="space-y-1">
        <span class="text-xs text-[var(--text-secondary)]">长期访问令牌 (Long-Lived Token)</span>
        <input
          v-model="draft.home_assistant.token"
          type="password"
          placeholder="粘贴 HA 个人资料页生成的 Token"
          class="glass-card h-11 w-full rounded-xl px-3 outline-none"
        />
      </label>
      <label class="space-y-1 sm:col-span-2">
        <span class="text-xs text-[var(--text-secondary)]">待机页快捷控制实体 ID（逗号分隔）</span>
        <input
          v-model="haEntitiesText"
          placeholder="例如：light.living_room, switch.desk_lamp, fan.bedroom"
          class="glass-card h-11 w-full rounded-xl px-3 font-mono text-xs outline-none"
        />
      </label>
    </div>

    <div class="glass-card flex items-center justify-between rounded-2xl px-4 py-3 text-xs text-[var(--text-secondary)]">
      <span>
        当前状态：{{ store.haEnabled ? `已连通，已加载 ${store.haEntities.length} 个实体` : "未启用或未连通" }}
      </span>
      <button
        type="button"
        @click="store.refreshHa()"
        class="glass-card flex h-8 items-center gap-1.5 rounded-xl px-3 text-xs"
      >
        <RefreshCw :size="13" />
        <span>测试刷新</span>
      </button>
    </div>
  </div>
</template>
