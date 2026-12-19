import { VRM, VRMExpressionPresetName } from '@pixiv/three-vrm';
import { AssistantState, AvatarEmotion } from '../types/avatar';

type ExpressionWeights = Partial<Record<VRMExpressionPresetName | string, number>>;

const EMOTION_PRESETS: Record<AvatarEmotion, ExpressionWeights> = {
  idle:       { relaxed: 0.22 },
  happy:      { happy: 0.48, relaxed: 0.15 },
  smiling:    { happy: 0.34, relaxed: 0.22 },
  listening:  { happy: 0.18, relaxed: 0.14 },
  thinking:   { relaxed: 0.10, lookUp: 0.15 },
  speaking:   { happy: 0.25 },
  excited:    { happy: 0.65, surprised: 0.18 },
  sad:        { sad: 0.60 },
  angry:      { angry: 0.50 },
  confused:   { surprised: 0.24, sad: 0.15 },
  surprised:  { surprised: 0.72, aa: 0.18 },
  shy:        { happy: 0.36, relaxed: 0.22, lookDown: 0.12 },
  supportive: { happy: 0.42, relaxed: 0.28 },
};

/**
 * Infers an appropriate facial emotion from assistant state & spoken text.
 */
export function inferEmotionFromContext(
  state: AssistantState,
  speaking: boolean,
  muted: boolean,
  explicitEmotion?: AvatarEmotion,
  transcript?: string,
): AvatarEmotion {
  if (explicitEmotion && explicitEmotion !== 'idle') return explicitEmotion;
  if (muted || state === 'SLEEPING') return 'idle';
  if (state === 'THINKING' || state === 'PROCESSING') return 'thinking';

  if (transcript) {
    const t = transcript.toLowerCase();
    if (/(sorry|don't worry|care|sad|tough|miss|unfortunately|kavalai)/.test(t)) return 'sad';
    if (/(awesome|super|yay|great|congrats|amazing|wow|perfect|complete aayiduchu)/.test(t)) return 'excited';
    if (/(hello|hi |hey|good morning|good evening|vanakkam|sollunga|welcome)/.test(t)) return 'happy';
    if (/(really\?|what!|whoa|surprise)/.test(t)) return 'surprised';
    if (/(hmm|not sure|confused|maybe|check)/.test(t)) return 'confused';
    if (/(cute|haha|hehe|blush|thanks|thank you|nandri)/.test(t)) return 'shy';
    if (/(here for you|help panren|pathukuren|support|of course)/.test(t)) return 'supportive';
  }

  if (speaking || state === 'SPEAKING') return 'smiling';
  if (state === 'LISTENING') return 'listening';
  return 'idle';
}

/**
 * Smoothly blends VRM facial expression presets and drives natural blinking.
 */
export class AvatarExpressionController {
  private current: Record<string, number> = {};
  private blinkTimer = 2.6;
  private blinkProgress = -1;
  private blinkWeight = 0;

  public reset(): void {
    this.current = {};
    this.blinkTimer = 2.4;
    this.blinkProgress = -1;
    this.blinkWeight = 0;
  }

  public update(
    vrm: VRM,
    dt: number,
    emotion: AvatarEmotion,
    muted: boolean,
    sleeping: boolean,
  ): void {
    const mgr = vrm.expressionManager;
    if (!mgr) return;

    // 1. Natural blinking / resting eyes
    if (muted || sleeping) {
      this.blinkWeight += (0.95 - this.blinkWeight) * (1 - Math.exp(-dt / 0.1));
    } else if (this.blinkProgress >= 0) {
      this.blinkProgress += dt / 0.15;
      if (this.blinkProgress >= 1) {
        this.blinkProgress = -1;
        this.blinkWeight = 0;
        this.blinkTimer = 2.4 + Math.random() * 3.0;
      } else {
        this.blinkWeight = Math.sin(this.blinkProgress * Math.PI);
      }
    } else {
      this.blinkTimer -= dt;
      if (this.blinkTimer <= 0) {
        this.blinkProgress = 0;
      }
      this.blinkWeight += (0 - this.blinkWeight) * (1 - Math.exp(-dt / 0.05));
    }

    // 2. Smoothly blend all emotion presets
    const target = EMOTION_PRESETS[emotion] ?? EMOTION_PRESETS.idle;
    const trackedKeys = new Set<string>([
      'happy', 'sad', 'angry', 'surprised', 'relaxed', 'neutral',
      'lookUp', 'lookDown', 'lookLeft', 'lookRight', 'blush',
      ...Object.keys(this.current),
      ...Object.keys(target),
    ]);

    const blendRate = 1 - Math.exp(-dt / 0.18);
    for (const key of trackedKeys) {
      // Never overwrite mouth viseme keys owned by AvatarLipSyncController
      if (key === 'aa' || key === 'ih' || key === 'ou' || key === 'ee' || key === 'oh') {
        if (key === 'aa' && target.aa) {
          // Only apply surprised 'aa' gently if not speaking
        } else {
          continue;
        }
      }
      const want = target[key] ?? 0;
      const prev = this.current[key] ?? 0;
      const next = prev + (want - prev) * blendRate;
      this.current[key] = next;
      try {
        mgr.setValue(key, Math.max(0, Math.min(1, next)));
      } catch {
        // Ignore blendshapes absent on the loaded VRM
      }
    }

    // 3. Apply blink weight
    try {
      mgr.setValue(VRMExpressionPresetName.Blink, Math.max(0, Math.min(1, this.blinkWeight)));
    } catch {
      try {
        mgr.setValue('blink', this.blinkWeight);
      } catch {
        // ignore
      }
    }
  }
}
