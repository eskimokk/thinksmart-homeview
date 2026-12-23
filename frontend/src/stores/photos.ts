import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { apiGet, type PhotoGalleryState, type PhotoItem } from "../api/client";

export interface PhotoControlTick {
  seq: number;
  action: "next" | "prev" | "select";
  photo_id?: string;
}

export const usePhotoStore = defineStore("photos", () => {
  const photos = ref<PhotoItem[]>([]);
  const selectedPhotoId = ref("");
  const currentPhoto = computed(() => photos.value.find((p) => p.id === selectedPhotoId.value) ?? photos.value[0] ?? null);
  let shuffleBag: string[] = [];
  let lastOrder: "shuffle" | "sequential" = "shuffle";
  let galleryVersion = 0;
  const photoStats = ref({
    count: 0,
    total_bytes: 0,
    max_photos: 200,
    max_total_bytes: 150 * 1024 * 1024,
  });
  const photoControlTick = ref<PhotoControlTick>({
    seq: 0,
    action: "next",
  });

  function applyPhotoGallery(data: PhotoGalleryState) {
    galleryVersion += 1;
    const oldIds = photos.value.map((p) => p.id).join("\n");
    photos.value = data.photos || [];
    if (oldIds !== photos.value.map((p) => p.id).join("\n")) shuffleBag = [];
    // Keep the same photo when uploads or deletes reorder the gallery.
    if (!photos.value.some((p) => p.id === selectedPhotoId.value)) {
      selectedPhotoId.value = photos.value[0]?.id || "";
    }
    photoStats.value = {
      count: data.count ?? photos.value.length,
      total_bytes: data.total_bytes ?? 0,
      max_photos: data.max_photos ?? 200,
      max_total_bytes: data.max_total_bytes ?? 150 * 1024 * 1024,
    };
  }

  function stepPhoto(delta: 1 | -1, order: "shuffle" | "sequential") {
    const total = photos.value.length;
    if (total <= 1) return;
    if (order !== lastOrder) {
      shuffleBag = [];
      lastOrder = order;
    }
    const currentId = currentPhoto.value?.id;
    if (delta === 1 && order === "shuffle") {
      shuffleBag = shuffleBag.filter((id) => id !== currentId);
      if (!shuffleBag.length) {
        shuffleBag = photos.value.filter((p) => p.id !== currentId).map((p) => p.id);
        for (let i = shuffleBag.length - 1; i > 0; i -= 1) {
          const j = Math.floor(Math.random() * (i + 1));
          [shuffleBag[i], shuffleBag[j]] = [shuffleBag[j], shuffleBag[i]];
        }
      }
      selectedPhotoId.value = shuffleBag.shift() || currentId || "";
      return;
    }
    const index = Math.max(0, photos.value.findIndex((p) => p.id === currentId));
    selectedPhotoId.value = photos.value[(index + delta + total) % total].id;
  }

  function handlePhotoControl(payload: { action?: "next" | "prev" | "select"; photo_id?: string }, order: "shuffle" | "sequential") {
    if (!payload.action) return;
    if (payload.action === "select" && payload.photo_id) {
      selectedPhotoId.value = payload.photo_id;
    } else if (payload.action === "next" || payload.action === "prev") {
      stepPhoto(payload.action === "next" ? 1 : -1, order);
    }
    photoControlTick.value = {
      seq: photoControlTick.value.seq + 1,
      action: payload.action,
      photo_id: payload.photo_id,
    };
  }

  async function refreshPhotos() {
    const version = galleryVersion;
    try {
      const data = await apiGet<PhotoGalleryState>("/api/photos");
      if (version === galleryVersion) applyPhotoGallery(data);
    } catch {
      // keep current list when offline
    }
  }

  return {
    photos,
    currentPhoto,
    photoStats,
    photoControlTick,
    applyPhotoGallery,
    handlePhotoControl,
    stepPhoto,
    refreshPhotos,
  };
});
