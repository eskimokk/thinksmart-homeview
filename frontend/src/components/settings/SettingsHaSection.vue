<script setup lang="ts">
import { RefreshCw } from "lucide-vue-next";
import type { AppConfig } from "../../api/client";
import AppleSwitch from "../AppleSwitch.vue";
import { useAppStore } from "../../stores/app";

defineProps<{ draft: AppConfig }>();
const haEntitiesText = defineModel<string>("haEntitiesText", { required: true });
const store = useAppStore();
</script>

<template>
  <div class="space-y-6 text-sm">
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">Home Assistant 联动</h3>
      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <div>
            <p class="font-medium text-[var(--text-primary)]">启用智能家居快捷控制</p>
            <p class="text-xs text-[var(--text-muted)]">关闭或未配置时，待机页自动隐藏右侧快捷条</p>
          </div>
          <AppleSwitch v-model="draft.home_assistant.enabled" label="启用 Home Assistant" />
        </div>

        <div class="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2">
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">服务器地址</span>
            <input
              v-model="draft.home_assistant.url"
              placeholder="http://homeassistant.local:8123"
              class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1">
            <span class="text-xs text-[var(--text-secondary)]">长期访问令牌</span>
            <input
              v-model="draft.home_assistant.token"
              type="password"
              placeholder="粘贴长期访问 Token"
              class="surface-field h-11 w-full rounded-xl px-3.5 text-sm text-[var(--text-primary)] outline-none"
            />
          </label>
          <label class="space-y-1 sm:col-span-2">
            <span class="text-xs text-[var(--text-secondary)]">待机页展示的设备实体 ID（逗号分隔）</span>
            <input
              v-model="haEntitiesText"
              placeholder="例如：light.living_room, switch.desk_lamp, fan.bedroom"
              class="surface-field h-11 w-full rounded-xl px-3.5 font-mono text-xs text-[var(--text-primary)] outline-none"
            />
          </label>
        </div>

        <div class="flex min-h-[54px] items-center justify-between px-4 py-3 text-xs text-[var(--text-secondary)]">
          <span>
            连接状态：{{ store.haEnabled ? `已连通 · 已加载 ${store.haEntities.length} 个设备` : "未启用或未连通" }}
          </span>
          <button
            type="button"
            @click="store.refreshHa()"
            class="surface-field flex h-9 items-center gap-1.5 rounded-full px-3.5 text-xs text-[var(--text-secondary)] active:scale-95"
          >
            <RefreshCw :size="13" />
            <span>测试刷新</span>
          </button>
        </div>
      </div>
    </section>
  </div>
</template>
