<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    disabled?: boolean;
    label?: string;
  }>(),
  {
    disabled: false,
    label: "",
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  change: [value: boolean];
}>();

function toggle() {
  if (props.disabled) return;
  const next = !props.modelValue;
  emit("update:modelValue", next);
  emit("change", next);
}
</script>

<template>
  <button
    type="button"
    role="switch"
    :aria-checked="modelValue"
    :aria-label="label || undefined"
    :disabled="disabled"
    @click="toggle"
    class="group -my-1.5 inline-flex min-h-[44px] min-w-[56px] shrink-0 items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-text)] disabled:opacity-45"
  >
    <span
      class="relative inline-flex h-[32px] w-[54px] items-center rounded-full border-[1.5px] p-[1.5px] transition-colors duration-200"
      :class="
        modelValue
          ? 'border-[var(--switch-on-border)] bg-[var(--signal-positive)]'
          : 'border-[var(--switch-off-border)] bg-[var(--switch-off)]'
      "
    >
      <span
        class="pointer-events-none block h-[26px] w-[26px] rounded-full border border-black/12 bg-white shadow-[0_2px_6px_rgba(0,0,0,0.3)] transition-transform duration-200 ease-out"
        :style="{ transform: modelValue ? 'translateX(22px)' : 'translateX(0px)' }"
      />
    </span>
  </button>
</template>
