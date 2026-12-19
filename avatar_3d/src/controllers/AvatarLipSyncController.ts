import { VRM, VRMExpressionPresetName } from '@pixiv/three-vrm';

/**
 * Drives VRM mouth blendshapes (`aa`, `ih`, `ou`, `ee`, `oh`) from either:
 * 1. Backend 50 Hz formant visemes (`vOpen`, `vWide`, `amp`), OR
 * 2. Local Web Audio API `AnalyserNode` spectral energy when attached.
 */
export class AvatarLipSyncController {
  private open = 0;
  private wide = 0.5;
  private time = 0;

  private audioCtx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private freqBuf: Uint8Array<ArrayBuffer> | null = null;

  public attachAudioStream(stream: MediaStream): void {
    try {
      const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.audioCtx = new Ctx();
      const source = this.audioCtx.createMediaStreamSource(stream);
      this.analyser = this.audioCtx.createAnalyser();
      this.analyser.fftSize = 256;
      source.connect(this.analyser);
      this.freqBuf = new Uint8Array(this.analyser.frequencyBinCount);
    } catch {
      this.analyser = null;
    }
  }

  public detachAudio(): void {
    try {
      this.audioCtx?.close();
    } catch {
      // ignore
    }
    this.audioCtx = null;
    this.analyser = null;
    this.freqBuf = null;
  }

  private sampleWebAudio(): { amp: number; open: number; wide: number } | null {
    if (!this.analyser || !this.freqBuf) return null;
    this.analyser.getByteFrequencyData(this.freqBuf);
    let low = 0;
    let mid = 0;
    let high = 0;
    const n = this.freqBuf.length;
    for (let i = 0; i < n; i++) {
      const v = this.freqBuf[i] / 255;
      if (i < n * 0.2) low += v;
      else if (i < n * 0.55) mid += v;
      else high += v;
    }
    low /= Math.max(1, n * 0.2);
    mid /= Math.max(1, n * 0.35);
    high /= Math.max(1, n * 0.45);
    const amp = Math.min(1, (low + mid) * 0.85);
    const wide = Math.min(1, Math.max(0, 0.35 + (high - low) * 0.9));
    return { amp, open: amp, wide };
  }

  public update(
    vrm: VRM,
    dt: number,
    speaking: boolean,
    muted: boolean,
    amp: number,
    vOpen: number | null,
    vWide: number,
  ): void {
    const mgr = vrm.expressionManager;
    if (!mgr) return;
    this.time += dt;

    let targetOpen = 0;
    let targetWide = 0.5;

    if (speaking && !muted) {
      if (vOpen !== null && !Number.isNaN(vOpen)) {
        targetOpen = Math.max(0, Math.min(1, vOpen));
        targetWide = Math.max(0, Math.min(1, vWide));
      } else {
        const web = this.sampleWebAudio();
        if (web && web.amp > 0.04) {
          targetOpen = web.open;
          targetWide = web.wide;
        } else {
          targetOpen = Math.min(1, Math.max(0, amp * 1.15));
          targetWide = 0.45 + 0.25 * Math.sin(this.time * 9.5);
        }
      }
    }

    const tau = targetOpen > this.open ? 0.018 : 0.028;
    const k = 1 - Math.exp(-dt / tau);
    this.open += (targetOpen - this.open) * k;
    this.wide += (targetWide - this.wide) * k;

    // Map continuous (openness, width) to VRM vowel blendshapes
    const o = this.open;
    const w = this.wide;
    const weights: Record<string, number> = {
      [VRMExpressionPresetName.Aa]: o * (0.55 + 0.25 * (1 - Math.abs(w - 0.5) * 2)),
      [VRMExpressionPresetName.Ih]: o * Math.max(0, (w - 0.52) * 1.4),
      [VRMExpressionPresetName.Ee]: o * Math.max(0, (w - 0.42) * 0.9),
      [VRMExpressionPresetName.Ou]: o * Math.max(0, (0.48 - w) * 1.5),
      [VRMExpressionPresetName.Oh]: o * Math.max(0, (0.58 - w) * 0.95),
    };

    for (const [key, val] of Object.entries(weights)) {
      try {
        mgr.setValue(key, Math.max(0, Math.min(1, val)));
      } catch {
        // ignore missing preset
      }
    }
  }
}
