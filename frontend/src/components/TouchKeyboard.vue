<script setup lang="ts">
import { ref } from "vue";
import { Delete, X } from "lucide-vue-next";

const props = defineProps<{
  visible: boolean;
  title?: string;
  confirmLabel?: string;
  modelValue: string;
}>();

const emit = defineEmits<{
  "update:modelValue": [value: string];
  confirm: [value: string];
  close: [];
}>();

const shift = ref(false);
const symbols = ref(false);

const alphaRows = [
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"],
  ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p"],
  ["a", "s", "d", "f", "g", "h", "j", "k", "l"],
  ["z", "x", "c", "v", "b", "n", "m", "-", "_"],
];

const symbolRows = [
  ["!", "@", "#", "$", "%", "^", "&", "*", "(", ")"],
  ["-", "_", "=", "+", "[", "]", "{", "}", "|", "\\"],
  [";", ":", "'", '"', ",", ".", "/", "?", "~", "`", "<", ">"],
];

function tapKey(ch: string) {
  const out = !symbols.value && shift.value ? ch.toUpperCase() : ch;
  emit("update:modelValue", props.modelValue + out);
}

function backspace() {
  emit("update:modelValue", props.modelValue.slice(0, -1));
}
</script>

<template>
  <div
    v-if="visible"
    class="fixed inset-0 z-50 flex items-end justify-center bg-black/60 p-4"
    @click.self="emit('close')"
  >
    <div class="surface-chrome w-full max-w-4xl rounded-[28px] p-4 text-[var(--text-primary)]">
      <div class="mb-3 flex items-center justify-between gap-3">
        <div class="min-w-0 flex-1">
          <p class="text-xs font-medium text-[var(--text-secondary)]">{{ title || "屏幕触控键盘" }}</p>
          <div
            class="surface-field mt-1 flex h-13 items-center truncate rounded-2xl px-4 font-mono text-base tracking-wide text-[var(--text-primary)]"
          >
            <span v-if="modelValue">{{ modelValue }}</span>
            <span v-else class="text-[var(--text-muted)]">请输入内容…</span>
          </div>
        </div>
        <button
          type="button"
          aria-label="关闭键盘"
          @click="emit('close')"
          class="surface-field flex h-13 w-13 shrink-0 items-center justify-center rounded-2xl text-[var(--text-secondary)] active:scale-95"
        >
          <X :size="22" />
        </button>
      </div>

      <div class="space-y-2">
        <div
          v-for="(row, rIdx) in symbols ? symbolRows : alphaRows"
          :key="rIdx"
          class="flex justify-center gap-1.5"
        >
          <button
            v-for="k in row"
            :key="k"
            type="button"
            @click="tapKey(k)"
            class="kb-key flex h-13 min-w-[44px] flex-1 items-center justify-center rounded-xl text-lg font-medium active:scale-95"
          >
            {{ !symbols && shift ? k.toUpperCase() : k }}
          </button>
        </div>

        <div class="flex gap-2 pt-1">
          <button
            type="button"
            @click="shift = !shift"
            class="h-13 w-28 rounded-xl text-sm font-medium transition-colors active:scale-95"
            :class="shift ? 'bg-[var(--accent-fill)] text-white' : 'kb-key-alt'"
          >
            大小写
          </button>
          <button
            type="button"
            @click="symbols = !symbols"
            class="h-13 w-28 rounded-xl text-sm font-medium transition-colors active:scale-95"
            :class="symbols ? 'bg-[var(--accent-fill)] text-white' : 'kb-key-alt'"
          >
            {{ symbols ? "字母" : "符号" }}
          </button>
          <button
            type="button"
            @click="tapKey(' ')"
            class="kb-key h-13 flex-1 rounded-xl text-sm active:scale-[0.98]"
          >
            空格
          </button>
          <button
            type="button"
            aria-label="退格"
            @click="backspace()"
            class="kb-key-alt flex h-13 w-28 items-center justify-center rounded-xl active:scale-95"
          >
            <Delete :size="22" />
          </button>
          <button
            type="button"
            @click="emit('confirm', modelValue)"
            class="h-13 w-32 rounded-xl bg-[var(--accent-fill)] text-sm font-semibold text-white shadow-md active:scale-95"
          >
            {{ confirmLabel || "确认" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
