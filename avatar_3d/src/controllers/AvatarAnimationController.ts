import * as THREE from 'three';
import { VRM, VRMHumanBoneName } from '@pixiv/three-vrm';
import { AssistantState, AvatarEmotion, HandGesture, PointerGaze } from '../types/avatar';

interface BoneTarget {
  x: number;
  y: number;
  z: number;
}

const ZERO: BoneTarget = { x: 0, y: 0, z: 0 };

function lerpAngle(a: number, b: number, k: number): number {
  return a + (b - a) * k;
}

/**
 * Procedural humanoid bone animation controller for VRM avatars:
 * - Breathing & idle sway
 * - Head rotation, tilt, listening nods, thinking pose
 * - Speaking conversational arm/hand gestures & waving greetings
 * - Pointer gaze tracking via `vrm.lookAt`
 */
export class AvatarAnimationController {
  private time = 0;
  private waveTimer = 0;
  private peaceTimer = 0;
  private lookTarget = new THREE.Object3D();
  private currentEuler: Record<string, BoneTarget> = {};

  public triggerWave(duration = 2.0): void {
    this.waveTimer = Math.max(this.waveTimer, duration);
  }

  public triggerPeace(duration = 2.0): void {
    this.peaceTimer = Math.max(this.peaceTimer, duration);
  }

  private setBoneSmooth(
    vrm: VRM,
    bone: VRMHumanBoneName,
    target: BoneTarget,
    k: number,
  ): void {
    const node = vrm.humanoid?.getNormalizedBoneNode(bone);
    if (!node) return;
    const prev = this.currentEuler[bone] ?? { ...ZERO };
    const next = {
      x: lerpAngle(prev.x, target.x, k),
      y: lerpAngle(prev.y, target.y, k),
      z: lerpAngle(prev.z, target.z, k),
    };
    this.currentEuler[bone] = next;
    node.rotation.set(next.x, next.y, next.z);
  }

  public update(
    vrm: VRM,
    dt: number,
    state: AssistantState,
    speaking: boolean,
    muted: boolean,
    amp: number,
    emotion: AvatarEmotion,
    gesture: HandGesture,
    pointer: PointerGaze,
  ): void {
    this.time += dt;
    if (this.waveTimer > 0) this.waveTimer = Math.max(0, this.waveTimer - dt);
    if (this.peaceTimer > 0) this.peaceTimer = Math.max(0, this.peaceTimer - dt);

    if (gesture === 'wave') this.triggerWave(1.8);
    if (gesture === 'peace') this.triggerPeace(1.8);

    const t = this.time;
    const smooth = 1 - Math.exp(-dt / 0.14);

    // 1. Eye gaze tracking (VRM lookAt)
    if (vrm.lookAt) {
      if (!vrm.lookAt.target) {
        vrm.lookAt.target = this.lookTarget;
      }
      let gx = pointer.active ? pointer.x * 0.65 : Math.sin(t * 0.45) * 0.08;
      let gy = pointer.active ? pointer.y * 0.35 + 1.42 : 1.44 + Math.cos(t * 0.6) * 0.03;
      if (state === 'THINKING' || state === 'PROCESSING') {
        gx = 0.38 + Math.sin(t * 0.9) * 0.08;
        gy = 1.62;
      } else if (muted || state === 'SLEEPING') {
        gy = 1.28;
      }
      this.lookTarget.position.x += (gx - this.lookTarget.position.x) * smooth;
      this.lookTarget.position.y += (gy - this.lookTarget.position.y) * smooth;
      this.lookTarget.position.z = 1.6;
    }

    // 2. Breathing & torso sway
    const breath = Math.sin(t * 1.9);
    const spineX = 0.02 * breath + (state === 'LISTENING' ? 0.03 : 0);
    const chestX = 0.025 * breath + (speaking ? 0.03 * amp : 0);
    const swayZ = Math.sin(t * 0.85) * 0.022;
    const swayY = Math.sin(t * 0.55) * 0.03;

    this.setBoneSmooth(vrm, VRMHumanBoneName.Spine, { x: spineX, y: swayY * 0.5, z: swayZ * 0.5 }, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.Chest, { x: chestX, y: swayY, z: swayZ }, smooth);

    // 3. Head & neck animation
    let headX = Math.sin(t * 1.1) * 0.025 + (pointer.active ? -pointer.y * 0.14 : 0);
    let headY = Math.sin(t * 0.65) * 0.04 + (pointer.active ? pointer.x * 0.22 : 0);
    let headZ = Math.sin(t * 0.9) * 0.025;

    if (state === 'LISTENING') {
      // Gentle attentive nod + slight head tilt
      headX += 0.045 * Math.max(0, Math.sin(t * 2.6)) + 0.02;
      headZ += 0.06;
    } else if (state === 'THINKING' || state === 'PROCESSING') {
      headX -= 0.06;
      headY += 0.10;
      headZ -= 0.09;
    } else if (speaking) {
      headX += 0.05 * amp * Math.sin(t * 5.2);
      headY += 0.04 * Math.sin(t * 2.1);
      headZ += 0.03 * Math.cos(t * 2.8);
    } else if (emotion === 'confused') {
      headZ += 0.14;
    } else if (emotion === 'shy') {
      headX += 0.06;
      headZ -= 0.07;
    } else if (muted || state === 'SLEEPING') {
      headX += 0.10;
    }

    this.setBoneSmooth(vrm, VRMHumanBoneName.Neck, { x: headX * 0.4, y: headY * 0.4, z: headZ * 0.35 }, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.Head, { x: headX * 0.7, y: headY * 0.7, z: headZ * 0.7 }, smooth);

    // 4. Natural shoulders & arms (relaxed A-pose: +Z lowers LeftUpperArm, -Z lowers RightUpperArm)
    let lUpper: BoneTarget = { x: 0.04, y: 0.06, z: 1.18 + breath * 0.015 };
    let lLower: BoneTarget = { x: 0.08, y: 0.10, z: 0.18 };
    let rUpper: BoneTarget = { x: 0.04, y: -0.06, z: -1.18 - breath * 0.015 };
    let rLower: BoneTarget = { x: 0.08, y: -0.10, z: -0.18 };

    if (this.waveTimer > 0) {
      const wave = Math.sin(t * 10.5) * 0.28;
      rUpper = { x: -0.22, y: -0.18, z: -0.45 };
      rLower = { x: -0.15, y: -0.25, z: -1.30 + wave };
    } else if (this.peaceTimer > 0) {
      rUpper = { x: -0.32, y: -0.15, z: -0.62 };
      rLower = { x: -0.20, y: -0.45, z: -1.20 };
    } else if (state === 'THINKING' || state === 'PROCESSING') {
      // Thoughtful hand raised near chin
      rUpper = { x: -0.38, y: -0.22, z: -0.82 };
      rLower = { x: -0.32, y: -0.60, z: -1.05 };
    } else if (speaking && !muted) {
      // Subtle natural conversational arm/hand motion while keeping arms relaxed
      const gWave = Math.sin(t * 3.1) * (0.04 + 0.07 * amp);
      const gLift = Math.cos(t * 2.4) * (0.04 + 0.06 * amp);
      lUpper = { x: -0.12 + gWave, y: 0.14, z: 1.08 - 0.06 * amp };
      lLower = { x: -0.20 - gLift, y: 0.30, z: 0.34 };
      rUpper = { x: -0.14 - gWave, y: -0.14, z: -1.06 + 0.08 * amp };
      rLower = { x: -0.22 + gLift, y: -0.32, z: -0.38 };
    }

    this.setBoneSmooth(vrm, VRMHumanBoneName.LeftShoulder, { x: 0, y: 0, z: 0.03 * breath }, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.RightShoulder, { x: 0, y: 0, z: -0.03 * breath }, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.LeftUpperArm, lUpper, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.LeftLowerArm, lLower, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.RightUpperArm, rUpper, smooth);
    this.setBoneSmooth(vrm, VRMHumanBoneName.RightLowerArm, rLower, smooth);

    // 5. Update VRM spring bones (hair physics + clothing secondary motion)
    vrm.update(dt);
  }
}
