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
    class="fixed inset-0 z-50 flex items-end justify-center bg-black/60 p-2 sm:p-4"
    @click.self="emit('close')"
  >
    <div class="surface-chrome max-h-[92vh] w-full max-w-4xl overflow-y-auto rounded-[24px] p-2.5 text-[var(--text-primary)] sm:rounded-[28px] sm:p-4">
      <div class="mb-2.5 flex items-center justify-between gap-2 sm:mb-3 sm:gap-3">
        <div class="min-w-0 flex-1">
          <p class="text-xs font-medium text-[var(--text-secondary)]">{{ title || "屏幕触控键盘" }}</p>
          <div
            class="surface-field mt-1 flex h-11 items-center truncate rounded-2xl px-3 font-mono text-sm tracking-wide text-[var(--text-primary)] sm:h-13 sm:px-4 sm:text-base"
          >
            <span v-if="modelValue">{{ modelValue }}</span>
            <span v-else class="text-[var(--text-muted)]">请输入内容…</span>
          </div>
        </div>
        <button
          type="button"
          aria-label="关闭键盘"
          @click="emit('close')"
          class="surface-field flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl text-[var(--text-secondary)] active:scale-95 sm:h-13 sm:w-13"
        >
          <X :size="20" class="sm:h-[22px] sm:w-[22px]" />
        </button>
      </div>

      <div class="space-y-1.5 sm:space-y-2">
        <div
          v-for="(row, rIdx) in symbols ? symbolRows : alphaRows"
          :key="rIdx"
          class="flex justify-center gap-1 sm:gap-1.5"
        >
          <button
            v-for="k in row"
            :key="k"
            type="button"
            @click="tapKey(k)"
            class="kb-key flex h-11 min-w-0 flex-1 items-center justify-center rounded-lg text-sm font-medium active:scale-95 sm:h-13 sm:rounded-xl sm:text-lg"
          >
            {{ !symbols && shift ? k.toUpperCase() : k }}
          </button>
        </div>

        <div class="flex gap-1.5 pt-1 sm:gap-2">
          <button
            type="button"
            @click="shift = !shift"
            class="h-11 shrink-0 rounded-xl px-2.5 text-xs font-medium transition-colors active:scale-95 sm:h-13 sm:w-28 sm:px-0 sm:text-sm"
            :class="shift ? 'bg-[var(--accent-fill)] text-white' : 'kb-key-alt'"
          >
            大小写
          </button>
          <button
            type="button"
            @click="symbols = !symbols"
            class="h-11 shrink-0 rounded-xl px-2.5 text-xs font-medium transition-colors active:scale-95 sm:h-13 sm:w-28 sm:px-0 sm:text-sm"
            :class="symbols ? 'bg-[var(--accent-fill)] text-white' : 'kb-key-alt'"
          >
            {{ symbols ? "字母" : "符号" }}
          </button>
          <button
            type="button"
            @click="tapKey(' ')"
            class="kb-key h-11 min-w-0 flex-1 rounded-xl text-xs active:scale-[0.98] sm:h-13 sm:text-sm"
          >
            空格
          </button>
          <button
            type="button"
            aria-label="退格"
            @click="backspace()"
            class="kb-key-alt flex h-11 w-12 shrink-0 items-center justify-center rounded-xl active:scale-95 sm:h-13 sm:w-28"
          >
            <Delete :size="20" class="sm:h-[22px] sm:w-[22px]" />
          </button>
          <button
            type="button"
            @click="emit('confirm', modelValue)"
            class="h-11 shrink-0 rounded-xl bg-[var(--accent-fill)] px-3.5 text-xs font-semibold text-white shadow-md active:scale-95 sm:h-13 sm:w-32 sm:px-0 sm:text-sm"
          >
            {{ confirmLabel || "确认" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
