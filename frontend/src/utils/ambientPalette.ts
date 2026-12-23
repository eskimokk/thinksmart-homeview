import type { Track } from "../api/client";
import { findDemoTrack } from "../data/musicPreview";
import { coverThumbnail } from "./coverThumbnail";

export const DEFAULT_AMBIENT_PALETTE: [string, string] = ["224, 114, 96", "164, 94, 132"];

const AMBIENT_PALETTES: Array<[string, string]> = [
  ["224, 114, 96", "164, 94, 132"],
  ["218, 148, 86", "156, 88, 94"],
  ["196, 102, 136", "134, 96, 158"],
  ["214, 122, 82", "132, 112, 92"],
  ["184, 132, 96", "126, 98, 124"],
];

function hashPalette(seed: string): [string, string] {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) hash = (hash * 31 + seed.charCodeAt(i)) >>> 0;
  return AMBIENT_PALETTES[hash % AMBIENT_PALETTES.length];
}

function boostAmbientRgb(r: number, g: number, b: number): string {
  const max = Math.max(r, g, b, 1);
  const scale = max < 180 ? 180 / max : 1;
  return `${Math.min(245, Math.round(r * scale))}, ${Math.min(235, Math.round(g * scale))}, ${Math.min(235, Math.round(b * scale))}`;
}

export function resolveTrackAmbientPalette(
  track: Track | null,
  onExtracted: (primary: string, secondary: string) => void,
): void {
  if (!track) {
    onExtracted(...DEFAULT_AMBIENT_PALETTE);
    return;
  }
  const demo = findDemoTrack(track.id);
  if (demo) {
    onExtracted(demo.accentPrimary, demo.accentSecondary);
    return;
  }

  onExtracted(...hashPalette(`${track.id}:${track.name}`));
  if (!track.cover) return;

  const img = new Image();
  img.crossOrigin = "anonymous";
  img.onload = () => {
    try {
      const canvas = document.createElement("canvas");
      canvas.width = 16;
      canvas.height = 16;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(img, 0, 0, 16, 16);
      const data = ctx.getImageData(0, 0, 16, 16).data;
      let r1 = 0, g1 = 0, b1 = 0, c1 = 0, r2 = 0, g2 = 0, b2 = 0, c2 = 0;
      for (let i = 0; i < data.length; i += 4) {
        if (i < data.length / 2) {
          r1 += data[i]; g1 += data[i + 1]; b1 += data[i + 2]; c1 += 1;
        } else {
          r2 += data[i]; g2 += data[i + 1]; b2 += data[i + 2]; c2 += 1;
        }
      }
      if (c1 > 0 && c2 > 0) {
        onExtracted(boostAmbientRgb(r1 / c1, g1 / c1, b1 / c1), boostAmbientRgb(r2 / c2, g2 / c2, b2 / c2));
      }
    } catch {
      // Cross-origin cover without CORS headers keeps deterministic hash palette
    }
  };
  img.src = coverThumbnail(track.cover, 32);
}
