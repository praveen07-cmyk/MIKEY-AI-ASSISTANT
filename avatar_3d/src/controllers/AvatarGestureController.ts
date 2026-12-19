import { FilesetResolver, HandLandmarker, NormalizedLandmark } from '@mediapipe/tasks-vision';
import { HandGesture } from '../types/avatar';

export type GestureCallback = (gesture: HandGesture, confidence: number) => void;

/**
 * Webcam-based MediaPipe Hands gesture recognizer (opt-in only).
 * Requests camera permission strictly when `start()` is called by the user,
 * and shuts down the video stream immediately on `stop()`.
 */
export class AvatarGestureController {
  private landmarker: HandLandmarker | null = null;
  private stream: MediaStream | null = null;
  private video: HTMLVideoElement | null = null;
  private rafId: number | null = null;
  private running = false;
  private lastEmitTs = 0;
  private lastGesture: HandGesture = 'none';
  private wristHistory: number[] = [];

  public async start(onGesture: GestureCallback): Promise<boolean> {
    if (this.running) return true;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        video: { width: 320, height: 240, facingMode: 'user' },
        audio: false,
      });

      const vision = await FilesetResolver.forVisionTasks(
        'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.17/wasm',
      );
      this.landmarker = await HandLandmarker.createFromOptions(vision, {
        baseOptions: {
          modelAssetPath:
            'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task',
          delegate: 'GPU',
        },
        runningMode: 'VIDEO',
        numHands: 1,
      });

      const video = document.createElement('video');
      video.srcObject = this.stream;
      video.playsInline = true;
      video.muted = true;
      await video.play();
      this.video = video;
      this.running = true;

      const loop = () => {
        if (!this.running || !this.video || !this.landmarker) return;
        const now = performance.now();
        if (this.video.readyState >= 2) {
          const result = this.landmarker.detectForVideo(this.video, now);
          const lm = result.landmarks?.[0];
          if (lm && lm.length === 21) {
            const g = this.classify(lm);
            if (g !== 'none' && (g !== this.lastGesture || now - this.lastEmitTs > 1800)) {
              this.lastGesture = g;
              this.lastEmitTs = now;
              onGesture(g, 0.9);
            }
          }
        }
        this.rafId = requestAnimationFrame(loop);
      };
      this.rafId = requestAnimationFrame(loop);
      return true;
    } catch {
      this.stop();
      return false;
    }
  }

  public stop(): void {
    this.running = false;
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    if (this.stream) {
      this.stream.getTracks().forEach((t) => t.stop());
      this.stream = null;
    }
    this.video = null;
    try {
      this.landmarker?.close();
    } catch {
      // ignore
    }
    this.landmarker = null;
    this.wristHistory = [];
  }

  private classify(lm: NormalizedLandmark[]): HandGesture {
    const ext = (tip: number, pip: number) => lm[tip].y < lm[pip].y - 0.025;
    const indexUp = ext(8, 6);
    const middleUp = ext(12, 10);
    const ringUp = ext(16, 14);
    const pinkyUp = ext(20, 18);
    const thumbUp = lm[4].y < lm[3].y - 0.03 && lm[4].y < lm[5].y;

    this.wristHistory.push(lm[0].x);
    if (this.wristHistory.length > 12) this.wristHistory.shift();
    const waveSpan =
      this.wristHistory.length >= 8
        ? Math.max(...this.wristHistory) - Math.min(...this.wristHistory)
        : 0;

    if (indexUp && middleUp && ringUp && pinkyUp) {
      return waveSpan > 0.14 ? 'wave' : 'open_palm';
    }
    if (indexUp && middleUp && !ringUp && !pinkyUp) return 'peace';
    if (indexUp && !middleUp && !ringUp && !pinkyUp) return 'pointing';
    if (thumbUp && !indexUp && !middleUp && !ringUp && !pinkyUp) return 'thumbs_up';
    if (!indexUp && !middleUp && !ringUp && !pinkyUp) return 'closed_fist';
    return 'none';
  }
}
