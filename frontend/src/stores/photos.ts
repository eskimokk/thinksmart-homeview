import { defineStore } from "pinia";
import { ref } from "vue";
import { apiGet, type PhotoGalleryState, type PhotoItem } from "../api/client";

export interface PhotoControlTick {
  seq: number;
  action: "next" | "prev" | "select";
  photo_id?: string;
}

export const usePhotoStore = defineStore("photos", () => {
  const photos = ref<PhotoItem[]>([]);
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
    photos.value = data.photos || [];
    photoStats.value = {
      count: data.count ?? photos.value.length,
      total_bytes: data.total_bytes ?? 0,
      max_photos: data.max_photos ?? 200,
      max_total_bytes: data.max_total_bytes ?? 150 * 1024 * 1024,
    };
  }

  function handlePhotoControl(payload: { action?: "next" | "prev" | "select"; photo_id?: string }) {
    if (!payload.action) return;
    photoControlTick.value = {
      seq: photoControlTick.value.seq + 1,
      action: payload.action,
      photo_id: payload.photo_id,
    };
  }

  async function refreshPhotos() {
    try {
      const data = await apiGet<PhotoGalleryState>("/api/photos");
      applyPhotoGallery(data);
    } catch {
      // keep current list when offline
    }
  }

  return {
    photos,
    photoStats,
    photoControlTick,
    applyPhotoGallery,
    handlePhotoControl,
    refreshPhotos,
  };
});
