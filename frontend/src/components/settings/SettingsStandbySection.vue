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
import AppleSwitch from "../AppleSwitch.vue";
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
const MAX_BATCH_FILES = 40;

function photoThumbUrl(url: string): string {
  return `${url}${url.includes("?") ? "&" : "?"}w=320`;
}

const intervalOptions = [
  { value: 15, label: "15 秒" },
  { value: 30, label: "30 秒" },
  { value: 60, label: "1 分钟" },
  { value: 300, label: "5 分钟" },
  { value: 0, label: "手动" },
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

async function selectStandbyMode(mode: "clock" | "photo_frame") {
  await patchUiOption({ standby_mode: mode }, mode === "photo_frame" ? "已切换为：电子相框待机" : "已切换为：时钟与天气待机");
}

async function toggleOverlaySwitch(field: "photo_show_clock" | "photo_show_weather", next: boolean) {
  const prev = props.draft.ui[field];
  props.draft.ui[field] = next;
  const ok = await patchUiOption({ [field]: next });
  if (!ok) props.draft.ui[field] = prev;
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
      if (batch.length && (batch.length >= MAX_BATCH_FILES || bytes + file.size > MAX_BATCH_BYTES)) {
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
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">待机显示模式（点击即刻生效）</h3>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <button
          type="button"
          @click="selectStandbyMode('clock')"
          class="surface-group relative flex cursor-pointer items-start gap-3.5 rounded-[22px] p-4 text-left transition-colors active:scale-[0.99]"
          :class="draft.ui.standby_mode === 'clock' ? 'border-[var(--accent-text)] bg-[var(--accent-soft)]' : ''"
        >
          <Clock :size="22" class="mt-0.5 shrink-0 text-[var(--accent-text)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">时钟与天气</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">超大清晰数字时钟、可展开明日预报与底部切歌条。</p>
          </div>
          <span
            v-if="draft.ui.standby_mode === 'clock'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>

        <button
          type="button"
          @click="selectStandbyMode('photo_frame')"
          class="surface-group relative flex cursor-pointer items-start gap-3.5 rounded-[22px] p-4 text-left transition-colors active:scale-[0.99]"
          :class="draft.ui.standby_mode === 'photo_frame' ? 'border-[var(--accent-text)] bg-[var(--accent-soft)]' : ''"
        >
          <Image :size="22" class="mt-0.5 shrink-0 text-[var(--accent-text)]" />
          <div class="min-w-0 flex-1 pr-6">
            <p class="text-sm font-semibold text-[var(--text-primary)]">电子相框</p>
            <p class="mt-1 text-xs text-[var(--text-secondary)]">全屏铺满沉浸轮播，导轨自动隐退呈现画框质感。</p>
          </div>
          <span
            v-if="draft.ui.standby_mode === 'photo_frame'"
            class="absolute top-3.5 right-3.5 flex h-6 w-6 items-center justify-center rounded-full bg-[var(--accent-fill)] text-white"
          >
            <Check :size="14" />
          </span>
        </button>
      </div>
    </section>

    <!-- 2. Photo Frame Playback Options (Grouped Inset List) -->
    <section class="space-y-2.5">
      <h3 class="px-1 text-xs font-semibold tracking-wide text-[var(--text-muted)]">相框轮播与角标</h3>
      <div class="surface-group divide-y divide-[var(--separator)] overflow-hidden rounded-[22px]">
        <div class="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5">
          <span class="text-sm font-medium text-[var(--text-primary)]">轮播间隔</span>
          <div class="segmented-track inline-flex flex-wrap items-center rounded-full p-1">
            <button
              v-for="opt in intervalOptions"
              :key="opt.value"
              type="button"
              @click="patchUiOption({ photo_interval_seconds: opt.value }, `轮播间隔已设为：${opt.label}`)"
              class="h-8 rounded-full px-3 text-xs font-medium transition-colors"
              :class="draft.ui.photo_interval_seconds === opt.value ? 'segmented-pill-active font-semibold' : 'text-[var(--text-secondary)]'"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5">
          <span class="text-sm font-medium text-[var(--text-primary)]">轮播顺序</span>
          <div class="segmented-track inline-flex items-center rounded-full p-1">
            <button
              v-for="opt in orderOptions"
              :key="opt.value"
              type="button"
              @click="patchUiOption({ photo_order: opt.value }, `轮播顺序已设为：${opt.label}`)"
              class="h-8 rounded-full px-3.5 text-xs font-medium transition-colors"
              :class="draft.ui.photo_order === opt.value ? 'segmented-pill-active font-semibold' : 'text-[var(--text-secondary)]'"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5">
          <span class="text-sm font-medium text-[var(--text-primary)]">画面适配</span>
          <div class="segmented-track inline-flex items-center rounded-full p-1">
            <button
              v-for="opt in fitOptions"
              :key="opt.value"
              type="button"
              @click="patchUiOption({ photo_fit: opt.value }, `画面适配已设为：${opt.label}`)"
              class="h-8 rounded-full px-3.5 text-xs font-medium transition-colors"
              :class="draft.ui.photo_fit === opt.value ? 'segmented-pill-active font-semibold' : 'text-[var(--text-secondary)]'"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <span class="text-sm font-medium text-[var(--text-primary)]">左下角显示时间与日期</span>
          <AppleSwitch
            :model-value="draft.ui.photo_show_clock"
            label="左下角显示时间与日期"
            @change="toggleOverlaySwitch('photo_show_clock', $event)"
          />
        </div>

        <div class="flex min-h-[58px] items-center justify-between gap-4 px-4 py-3">
          <span class="text-sm font-medium text-[var(--text-primary)]">右上角显示实时天气</span>
          <AppleSwitch
            :model-value="draft.ui.photo_show_weather"
            label="右上角显示实时天气"
            @change="toggleOverlaySwitch('photo_show_weather', $event)"
          />
        </div>
      </div>
    </section>

    <!-- 3. Local Photo Album Manager -->
    <section class="space-y-2.5">
      <div class="flex flex-wrap items-center justify-between gap-2 px-1">
        <div>
          <h3 class="text-xs font-semibold tracking-wide text-[var(--text-muted)]">
            相册管理（{{ store.photoStats.count }} 张 · {{ photoSizeLabel }}）
          </h3>
          <p class="mt-0.5 text-xs text-[var(--text-secondary)]">
            手机访问 <span class="font-mono text-[var(--accent-text)]">{{ lanAddress }}</span> 可直接批量传图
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
            class="flex h-10 items-center gap-1.5 rounded-full bg-[var(--accent-fill)] px-4 text-xs font-semibold text-white active:scale-95 disabled:opacity-60"
          >
            <Upload :size="15" />
            <span>{{ uploadingPhotos ? "上传中…" : "上传照片" }}</span>
          </button>
          <button
            v-if="store.photos.length > 0"
            type="button"
            @click="clearAllPhotos"
            class="surface-group flex h-10 items-center gap-1.5 rounded-full px-3.5 text-xs"
            :class="confirmClear ? 'border-[var(--signal-danger-border)] bg-[var(--signal-danger-bg)] font-medium text-[var(--signal-danger)]' : 'text-[var(--text-secondary)]'"
          >
            <Trash2 :size="14" />
            <span>{{ confirmClear ? "再点确认清空" : "清空" }}</span>
          </button>
        </div>
      </div>

      <div v-if="galleryVisible && store.photos.length > 0" class="surface-group grid grid-cols-3 gap-2.5 rounded-[22px] p-3 sm:grid-cols-4">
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
            aria-label="删除照片"
            :disabled="deletingPhotoIds.has(photo.id)"
            @click.stop="removePhoto(photo.id)"
            title="删除照片"
            class="absolute top-1.5 right-1.5 flex h-9 w-9 items-center justify-center rounded-full bg-black/75 text-white/90 hover:bg-rose-500 active:scale-95 disabled:opacity-50"
          >
            <X :size="15" />
          </button>
        </div>
      </div>
      <div v-else-if="!store.photos.length" class="surface-group rounded-[22px] px-4 py-6 text-center text-xs text-[var(--text-muted)]">
        暂无照片，点击右上角「上传照片」即可添加到电子相框。
      </div>
    </section>
  </div>
</template>
