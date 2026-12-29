import assert from "node:assert/strict";
import { build } from "../node_modules/esbuild/lib/main.js";

const { outputFiles } = await build({
  entryPoints: [new URL("../src/utils/voicePcm.ts", import.meta.url).pathname],
  bundle: true,
  format: "esm",
  write: false,
});
const { encodeWav16k } = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64"));

for (const inputRate of [44100, 48000]) {
  for (const [frequency, minRms, maxRms] of [[1000, 0.55, 0.58], [11000, 0, 0.01]]) {
    const input = Float32Array.from({ length: inputRate }, (_, i) =>
      0.8 * Math.sin(2 * Math.PI * frequency * i / inputRate));
    const wav = new DataView(await encodeWav16k(input, inputRate).arrayBuffer());
    assert.equal(wav.getUint32(24, true), 16000);
    assert.equal(wav.getUint32(40, true), 32000);
    let energy = 0;
    for (let i = 64; i < 15936; i += 1) energy += (wav.getInt16(44 + i * 2, true) / 32768) ** 2;
    const rms = Math.sqrt(energy / (15936 - 64));
    assert.ok(rms >= minRms && rms <= maxRms, `${inputRate} Hz source, ${frequency} Hz tone: RMS ${rms}`);
  }
}
console.log("voice-pcm: 4/4 passed");
