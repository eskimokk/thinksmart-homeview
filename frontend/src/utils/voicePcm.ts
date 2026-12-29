/**
 * A phase table keeps the windowed-sinc low-pass filter cheap enough to run
 * when recording ends. Filter before decimating to avoid folding high frequencies
 * into the 16 kHz ASR band.
 */
function resampleVoice(samples: Float32Array, inputRate: number, outputRate: number): Float32Array {
  if (inputRate === outputRate || !samples.length) return samples;
  const ratio = inputRate / outputRate;
  const phaseCount = 64;
  const radius = Math.ceil(12 * Math.max(1, ratio));
  const cutoff = 0.46 * Math.min(1, 1 / ratio);
  const table = Array.from({ length: phaseCount }, (_, phase) => {
    const coefficients = new Float32Array(2 * radius + 1);
    let sum = 0;
    for (let tap = -radius; tap <= radius; tap += 1) {
      const offset = tap - phase / phaseCount;
      if (Math.abs(offset) > radius) continue;
      const u = 2 * Math.PI * cutoff * offset;
      const sinc = u === 0 ? 1 : Math.sin(u) / u;
      const weight = sinc * (0.5 + 0.5 * Math.cos(Math.PI * offset / radius));
      coefficients[tap + radius] = weight;
      sum += weight;
    }
    return coefficients.map((weight) => weight / sum);
  });

  const output = new Float32Array(Math.floor(samples.length / ratio));
  for (let i = 0; i < output.length; i += 1) {
    const position = i * ratio;
    const center = Math.floor(position);
    const coefficients = table[Math.floor((position - center) * phaseCount)];
    const first = Math.max(-radius, -center);
    const last = Math.min(radius, samples.length - 1 - center);
    let sum = 0;
    for (let tap = first; tap <= last; tap += 1) {
      sum += samples[center + tap] * coefficients[tap + radius];
    }
    output[i] = sum;
  }
  return output;
}

export function encodeWav16k(samples: Float32Array, inputSampleRate: number): Blob {
  const targetRate = 16000;
  const resampled = resampleVoice(samples, inputSampleRate, targetRate);
  const outLength = resampled.length;
  const buffer = new ArrayBuffer(44 + outLength * 2);
  const view = new DataView(buffer);

  const writeStr = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + outLength * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, outLength * 2, true);

  let offset = 44;
  for (let i = 0; i < outLength; i += 1) {
    const s = Math.max(-1, Math.min(1, resampled[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

