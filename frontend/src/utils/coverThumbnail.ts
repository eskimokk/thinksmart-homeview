/** Request a display-sized image from NetEase's artwork CDN. */
export function coverThumbnail(src: string, size: number): string {
  try {
    const url = new URL(src);
    if (!url.hostname.endsWith(".music.126.net")) return src;
    url.searchParams.set("param", `${size}y${size}`);
    return url.href;
  } catch {
    return src;
  }
}
