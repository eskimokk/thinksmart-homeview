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
    class="fixed inset-0 z-50 flex items-end justify-center bg-black/70 p-4"
    @click.self="emit('close')"
  >
    <div class="w-full max-w-4xl rounded-3xl border border-white/15 bg-[#121621] p-4 text-white shadow-2xl">
      <div class="mb-3 flex items-center justify-between gap-3">
        <div class="flex-1">
          <p class="text-xs text-slate-400">{{ title || "屏幕触控键盘" }}</p>
          <div
            class="mt-1 flex h-13 items-center rounded-xl border border-white/15 bg-black/40 px-4 font-mono text-base tracking-wide"
          >
            {{ modelValue || "请输入内容…" }}
          </div>
        </div>
        <button
          type="button"
          @click="emit('close')"
          class="flex h-13 w-13 items-center justify-center rounded-xl bg-white/10 text-slate-300"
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
            class="flex h-13 min-w-[44px] flex-1 items-center justify-center rounded-xl bg-white/10 text-lg font-medium active:bg-sky-500 active:text-slate-950"
          >
            {{ !symbols && shift ? k.toUpperCase() : k }}
          </button>
        </div>

        <div class="flex gap-2 pt-1">
          <button
            type="button"
            @click="shift = !shift"
            class="h-13 w-28 rounded-xl text-sm font-medium"
            :class="shift ? 'bg-sky-500 text-slate-950' : 'bg-white/10 text-slate-200'"
          >
            大小写
          </button>
          <button
            type="button"
            @click="symbols = !symbols"
            class="h-13 w-28 rounded-xl text-sm font-medium"
            :class="symbols ? 'bg-sky-500 text-slate-950' : 'bg-white/10 text-slate-200'"
          >
            {{ symbols ? "字母" : "符号" }}
          </button>
          <button
            type="button"
            @click="tapKey(' ')"
            class="h-13 flex-1 rounded-xl bg-white/10 text-sm text-slate-300 active:bg-white/20"
          >
            空格
          </button>
          <button
            type="button"
            @click="backspace()"
            class="flex h-13 w-28 items-center justify-center rounded-xl bg-white/10 text-slate-200 active:bg-rose-500/30"
          >
            <Delete :size="22" />
          </button>
          <button
            type="button"
            @click="emit('confirm', modelValue)"
            class="h-13 w-32 rounded-xl bg-sky-500 text-sm font-semibold text-slate-950 active:scale-95"
          >
            {{ confirmLabel || "确认" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
