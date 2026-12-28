<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref } from "vue";
import { Check, Clock, Image, Trash2, Upload, X } from "lucide-vue-next";
import {
  apiDelete,
  apiPost,
  apiUpload,
  type AppConfig,
  type PhotoGalleryState,
} from "../../api/client";
import { useAppStore } from "../../stores/app";

const props = defineProps<{ draft: AppConfig }>();
const emit = defineEmits<{ (e: "notify", msg: string): void }>();
const store = useAppStore();

const fileInputRef = ref<HTMLInputElement | null>(null);
const uploadingPhotos = ref(false);
const confirmClear = ref(false);
const galleryVisible = ref(false);
const deletingPhotoIds = ref<Set<string>>(new Set());
let clearConfirmTimer: number | null = null;
const MAX_BATCH_BYTES = 20 * 1024 * 1024;

function photoThumbUrl(url: string): string {
  return `${url}${url.includes("?") ? "&" : "?"}w=320`;
}

const intervalOptions = [
  { value: 15, label: "15 秒" },
  { value: 30, label: "30 秒" },
  { value: 60, label: "1 分钟" },
  { value: 300, label: "5 分钟" },
  { value: 0, label: "手动固定" },
];

const orderOptions: Array<{ value: "shuffle" | "sequential"; label: string }> = [
  { value: "shuffle", label: "随机轮播" },
  { value: "sequential", label: "按顺序" },
];

const fitOptions: Array<{ value: "cover" | "contain"; label: string }> = [
  { value: "cover", label: "铺满屏幕" },
  { value: "contain", label: "完整显示" },
];

const photoSizeLabel = computed(() => {
  const bytes = store.photoStats.total_bytes || 0;
  if (bytes === 0) return "0 KB";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
});

const lanAddress = computed(() => {
  const ip = store.systemInfo?.ip || "127.0.0.1";
  const port = store.systemInfo?.port || 8765;
  return `http://${ip}:${port}`;
});

async function patchUiOption(partialUi: Partial<AppConfig["ui"]>, msg?: string) {
  try {
    await store.patchConfig({ ui: partialUi });
    Object.assign(props.draft.ui, partialUi);
    if (msg) emit("notify", msg);
    return true;
  } catch (err) {
    emit("notify", err instanceof Error ? `保存失败：${err.message}` : "保存失败");
    return false;
  }
}

async function toggleUiCheckbox(field: "photo_show_clock" | "photo_show_weather", event: Event) {
  const input = event.target as HTMLInputElement;
  const ok = await patchUiOption({ [field]: input.checked });
  if (!ok) {
    input.checked = Boolean(props.draft.ui[field]);
  }
}

async function selectStandbyMode(mode: "clock" | "photo_frame") {
  await patchUiOption({ standby_mode: mode }, mode === "photo_frame" ? "已切换为：电子相框待机" : "已切换为：时钟与天气待机");
}

function triggerPhotoPicker() {
  fileInputRef.value?.click();
}

async function handlePhotoUpload(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = input.files;
  if (!files || !files.length) return;

  uploadingPhotos.value = true;
  emit("notify", `正在上传并优化 ${files.length} 张照片…`);
  try {
    const batches: File[][] = [];
    let batch: File[] = [];
    let bytes = 0;
    let uploaded = 0;
    const errors: string[] = [];
    for (const file of Array.from(files)) {
      if (file.size > MAX_BATCH_BYTES) {
        errors.push(`${file.name}：单张图片超过 20 MB`);
        continue;
      }
      if (batch.length && bytes + file.size > MAX_BATCH_BYTES) {
        batches.push(batch);
        batch = [];
        bytes = 0;
      }
      batch.push(file);
      bytes += file.size;
    }
    if (batch.length) batches.push(batch);
    for (const group of batches) {
      const form = new FormData();
      group.forEach((file) => form.append("files", file));
      try {
        const res = await apiUpload<PhotoGalleryState & { uploaded?: unknown[]; errors?: string[] }>("/api/photos/upload", form);
        store.applyPhotoGallery(res);
        uploaded += res.uploaded?.length || 0;
        errors.push(...(res.errors || []));
      } catch (err) {
        const message = err instanceof Error ? err.message : "上传失败";
        errors.push(...group.map((file) => `${file.name}：${message}`));
      }
      emit("notify", `已处理 ${uploaded + errors.length}/${files.length} 张照片…`);
    }
    const errTip = errors.length ? `，${errors.length} 张未上传（${errors[0]}）` : "";
    emit("notify", `已上传 ${uploaded} 张照片${errTip}`);
  } catch (err) {
    emit("notify", err instanceof Error ? `上传失败：${err.message}` : "上传失败");
  } finally {
    uploadingPhotos.value = false;
    input.value = "";
  }
}

async function selectPhotoOnScreen(photoId: string) {
  try {
    await apiPost("/api/photos/control", { action: "select", photo_id: photoId });
    emit("notify", "已切换屏幕展示该照片");
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "切换失败");
  }
}

async function removePhoto(photoId: string) {
  if (deletingPhotoIds.value.has(photoId)) return;
  deletingPhotoIds.value = new Set(deletingPhotoIds.value).add(photoId);
  try {
    const res = await apiDelete<PhotoGalleryState>(`/api/photos/${encodeURIComponent(photoId)}`);
    store.applyPhotoGallery(res);
    emit("notify", "已删除照片");
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "删除失败");
  } finally {
    const next = new Set(deletingPhotoIds.value);
    next.delete(photoId);
    deletingPhotoIds.value = next;
  }
}

async function clearAllPhotos() {
  if (!confirmClear.value) {
    confirmClear.value = true;
    clearConfirmTimer = window.setTimeout(() => {
      confirmClear.value = false;
      clearConfirmTimer = null;
    }, 4000);
    return;
  }
  confirmClear.value = false;
  if (clearConfirmTimer !== null) {
    window.clearTimeout(clearConfirmTimer);
    clearConfirmTimer = null;
  }
  try {
    const res = await apiDelete<PhotoGalleryState & { ok: boolean }>("/api/photos");
    store.applyPhotoGallery(res);
    emit("notify", res.ok ? "已清空相册" : `未能删除全部照片，还剩 ${res.count} 张`);
  } catch (err) {
    emit("notify", err instanceof Error ? err.message : "清空失败");
  }
}

function clearTimerAndConfirm() {
  confirmClear.value = false;
  if (clearConfirmTimer !== null) window.clearTimeout(clearConfirmTimer);
  clearConfirmTimer = null;
}

onMounted(() => {
  galleryVisible.value = true;
  void store.refreshPhotos();
});
onActivated(() => { galleryVisible.value = true; });
onDeactivated(() => {
  galleryVisible.value = false;
  clearTimerAndConfirm();
});
onUnmounted(clearTimerAndConfirm);
</script>

<template>
  <div class="space-y-6">
    <!-- 1. Standby Mode Selection -->
    <div>
      <h3 class="text-sm font-semibold text-[var(--text-primary)]">
        待机显示模式（点击即刻生效 · 左侧「待机」键亦可快切）
      </h3>
      <div class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <button
          type="button"
          @click="selectStandbyMode('clock')"
          class="glass-card relative flex cursor-pointer items-start gap-3 rounded-2xl p-4 text-left transition-all active:scale-[0.99]"
          :class="
            draft.ui.standby_mode === 'clock'
              ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
              : 'hover:border-white/25'
          "
        >
          <Clock :size="22" class="mt-0.5 shrink-0 text-[var(--accent)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">时钟与天气</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              超大等宽数字时钟、实时天气卡片与可选 Home Assistant 快捷面板。
            </p>
          </div>
          <span
            v-if="draft.ui.standby_mode === 'clock'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>

        <button
          type="button"
          @click="selectStandbyMode('photo_frame')"
          class="glass-card relative flex cursor-pointer items-start gap-3 rounded-2xl p-4 text-left transition-all active:scale-[0.99]"
          :class="
            draft.ui.standby_mode === 'photo_frame'
              ? 'glass-card-strong border-[var(--accent)] ring-2 ring-[var(--accent)]/60'
              : 'hover:border-white/25'
          "
        >
          <Image :size="22" class="mt-0.5 shrink-0 text-[var(--accent)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">电子相框</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              全屏沉浸轮播本地相册（左下小字时间日期 · 右上天气 · 底部音乐条）。
            </p>
          </div>
          <span
            v-if="draft.ui.standby_mode === 'photo_frame'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>
      </div>
    </div>

    <!-- 2. Photo Frame Playback Options (Touch-friendly Pill Selectors, zero native select quirks) -->
    <div class="space-y-4 border-t border-[var(--border-subtle)] pt-5">
      <h3 class="text-sm font-semibold text-[var(--text-primary)]">电子相框播放选项</h3>

      <div class="space-y-2">
        <p class="text-xs text-[var(--text-secondary)]">轮播间隔</p>
        <div class="flex flex-wrap gap-2">
          <button
            v-for="opt in intervalOptions"
            :key="opt.value"
            type="button"
            @click="patchUiOption({ photo_interval_seconds: opt.value }, `轮播间隔已设为：${opt.label}`)"
            class="glass-card rounded-xl px-4 py-2 text-xs font-medium transition-colors"
            :class="
              draft.ui.photo_interval_seconds === opt.value
                ? 'glass-card-strong border-[var(--accent)] text-[var(--accent)]'
                : 'text-[var(--text-secondary)]'
            "
          >
            {{ opt.label }}
          </button>
        </div>
      </div>

      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div class="space-y-2">
          <p class="text-xs text-[var(--text-secondary)]">轮播顺序</p>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="opt in orderOptions"
              :key="opt.value"
              type="button"
              @click="patchUiOption({ photo_order: opt.value }, `轮播顺序已设为：${opt.label}`)"
              class="glass-card rounded-xl px-4 py-2 text-xs font-medium transition-colors"
              :class="
                draft.ui.photo_order === opt.value
                  ? 'glass-card-strong border-[var(--accent)] text-[var(--accent)]'
                  : 'text-[var(--text-secondary)]'
              "
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <div class="space-y-2">
          <p class="text-xs text-[var(--text-secondary)]">画面适配</p>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="opt in fitOptions"
              :key="opt.value"
              type="button"
              @click="patchUiOption({ photo_fit: opt.value }, `画面适配已设为：${opt.label}`)"
              class="glass-card rounded-xl px-4 py-2 text-xs font-medium transition-colors"
              :class="
                draft.ui.photo_fit === opt.value
                  ? 'glass-card-strong border-[var(--accent)] text-[var(--accent)]'
                  : 'text-[var(--text-secondary)]'
              "
            >
              {{ opt.label }}
            </button>
          </div>
        </div>
      </div>

      <div class="flex flex-wrap gap-6 pt-1 text-sm">
        <label class="flex cursor-pointer items-center gap-2.5">
          <input
            :checked="draft.ui.photo_show_clock"
            type="checkbox"
            class="h-4 w-4 accent-[var(--accent)]"
            @change="toggleUiCheckbox('photo_show_clock', $event)"
          />
          <span>左下角显示时间与日期</span>
        </label>
        <label class="flex cursor-pointer items-center gap-2.5">
          <input
            :checked="draft.ui.photo_show_weather"
            type="checkbox"
            class="h-4 w-4 accent-[var(--accent)]"
            @change="toggleUiCheckbox('photo_show_weather', $event)"
          />
          <span>右上角显示天气</span>
        </label>
      </div>
    </div>

    <!-- 3. Local Photo Album Manager -->
    <div class="border-t border-[var(--border-subtle)] pt-5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 class="text-sm font-semibold text-[var(--text-primary)]">
            相册照片管理（{{ store.photoStats.count }} 张 · {{ photoSizeLabel }}）
          </h3>
          <p class="mt-0.5 text-xs text-[var(--text-muted)]">
            用手机浏览器打开 <span class="font-mono text-[var(--accent)]">{{ lanAddress }}</span> 可直接批量上传；系统自动纠偏压缩护盘。
          </p>
        </div>
        <div class="flex items-center gap-2">
          <input
            ref="fileInputRef"
            type="file"
            accept="image/*"
            multiple
            class="hidden"
            @change="handlePhotoUpload"
          />
          <button
            type="button"
            :disabled="uploadingPhotos"
            @click="triggerPhotoPicker"
            class="flex h-11 items-center gap-1.5 rounded-xl bg-[var(--accent)] px-4 text-xs font-semibold text-white active:scale-95 disabled:opacity-60"
          >
            <Upload :size="16" />
            <span>{{ uploadingPhotos ? "上传中…" : "上传照片" }}</span>
          </button>
          <button
            v-if="store.photos.length > 0"
            type="button"
            @click="clearAllPhotos"
            class="glass-card flex h-11 items-center gap-1.5 rounded-xl px-3.5 text-xs"
            :class="confirmClear ? 'border-rose-500 text-rose-400' : 'text-[var(--text-secondary)]'"
          >
            <Trash2 :size="15" />
            <span>{{ confirmClear ? "再点确认清空" : "清空" }}</span>
          </button>
        </div>
      </div>

      <div v-if="galleryVisible && store.photos.length > 0" class="mt-4 grid grid-cols-3 gap-2.5 sm:grid-cols-4">
        <div
          v-for="photo in store.photos"
          :key="photo.id"
          class="group relative aspect-[16/10] overflow-hidden rounded-xl border border-white/10 bg-black/40"
        >
          <img
            :src="photoThumbUrl(photo.url)"
            alt=""
            loading="lazy"
            decoding="async"
            @click="selectPhotoOnScreen(photo.id)"
            class="h-full w-full cursor-pointer object-cover transition-transform duration-200 group-hover:scale-105"
            title="点击立即在屏幕展示"
          />
          <button
            type="button"
            :disabled="deletingPhotoIds.has(photo.id)"
            @click.stop="removePhoto(photo.id)"
            title="删除照片"
            class="absolute top-1.5 right-1.5 flex h-9 w-9 items-center justify-center rounded-full bg-black/75 text-white/90 hover:bg-rose-500 active:scale-95 disabled:opacity-50"
          >
            <X :size="15" />
          </button>
        </div>
      </div>
      <p v-else-if="!store.photos.length" class="mt-4 text-xs text-[var(--text-muted)]">
        暂无照片。点击「上传照片」或将图片放到设备 <span class="font-mono">backend/photos/</span> 目录即可自动识别。
      </p>
    </div>
  </div>
</template>
