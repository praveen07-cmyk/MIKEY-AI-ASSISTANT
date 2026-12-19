import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Canvas, useFrame, useThree } from '@react-three/fiber';
import { motion, AnimatePresence } from 'framer-motion';
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { VRM, VRMHumanBoneName, VRMLoaderPlugin, VRMUtils } from '@pixiv/three-vrm';
import { AvatarBridgeState, AvatarEmotion, PointerGaze } from '../types/avatar';
import { AvatarAnimationController } from '../controllers/AvatarAnimationController';
import { AvatarExpressionController, inferEmotionFromContext } from '../controllers/AvatarExpressionController';
import { AvatarLipSyncController } from '../controllers/AvatarLipSyncController';

interface SceneProps {
  bridge: AvatarBridgeState;
  vrmUrl: string | null;
  pointerRef: React.MutableRefObject<PointerGaze>;
  onLoaded: (meta: { name: string; presets: string[] }) => void;
  onMissingOrError: (reason: string) => void;
}

/**
 * 3D Holographic Rig Indicator shown ONLY when no `.vrm` file is loaded yet.
 * Never fakes a rigged character with a 2D image; visualizes live 3D voice
 * reactivity and state colors until the user supplies `config/mikey.vrm`.
 */
const HoloVRMPlaceholder: React.FC<{ bridge: AvatarBridgeState }> = ({ bridge }) => {
  const outerRef = useRef<THREE.Mesh>(null);
  const innerRef = useRef<THREE.Mesh>(null);
  const coreRef = useRef<THREE.Mesh>(null);

  useFrame((_, delta) => {
    const dt = Math.min(0.05, delta);
    const rate =
      bridge.state === 'THINKING' || bridge.state === 'PROCESSING'
        ? 2.2
        : bridge.speaking
          ? 1.4
          : 0.45;
    if (outerRef.current) {
      outerRef.current.rotation.z += dt * rate * 0.7;
      outerRef.current.rotation.x = Math.sin(performance.now() * 0.0008) * 0.25;
    }
    if (innerRef.current) {
      innerRef.current.rotation.y -= dt * rate;
    }
    if (coreRef.current) {
      const s = 1 + (bridge.muted ? 0 : bridge.amp * 0.28);
      coreRef.current.scale.setScalar(s);
    }
  });

  const accent = bridge.muted ? '#e06c75' : bridge.speaking ? '#87ceeb' : '#00d9ff';

  return (
    <group position={[0, 1.38, 0]}>
      <mesh ref={outerRef}>
        <torusGeometry args={[0.26, 0.005, 16, 80]} />
        <meshBasicMaterial color="#87ceeb" transparent opacity={0.80} />
      </mesh>
      <mesh ref={innerRef}>
        <torusGeometry args={[0.19, 0.004, 16, 64]} />
        <meshBasicMaterial color={accent} transparent opacity={0.72} />
      </mesh>
      <mesh ref={coreRef}>
        <icosahedronGeometry args={[0.095, 1]} />
        <meshStandardMaterial
          color="#bfefff"
          emissive={accent}
          emissiveIntensity={0.9 + bridge.amp * 1.4}
          wireframe
        />
      </mesh>
    </group>
  );
};

const VRMCharacterRig: React.FC<SceneProps> = ({
  bridge,
  vrmUrl,
  pointerRef,
  onLoaded,
  onMissingOrError,
}) => {
  const { scene, camera } = useThree();
  const [vrm, setVrm] = useState<VRM | null>(null);
  const animCtrl = useMemo(() => new AvatarAnimationController(), []);
  const exprCtrl = useMemo(() => new AvatarExpressionController(), []);
  const lipCtrl = useMemo(() => new AvatarLipSyncController(), []);
  const holoRingRef = useRef<THREE.Mesh>(null);
  const holoRing2Ref = useRef<THREE.Mesh>(null);
  const crystalGroupRef = useRef<THREE.Group>(null);
  const crystalShardsRef = useRef<THREE.Group>(null);

  const [focusY, setFocusY] = useState(1.24);

  // Frame camera toward upper body / bust portrait cleanly with headroom
  useEffect(() => {
    camera.position.set(0, focusY + 0.05, 1.48);
    camera.lookAt(0, focusY - 0.02, 0);
  }, [camera, focusY]);

  // Load VRM via @pixiv/three-vrm VRMLoaderPlugin
  useEffect(() => {
    if (!vrmUrl) {
      setVrm(null);
      return;
    }
    let cancelled = false;
    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));

    console.log('[MIKEY3D] loading VRM:', vrmUrl);
    loader.load(
      vrmUrl,
      (gltf) => {
        console.log('[MIKEY3D] GLTF loaded, has vrm:', Boolean(gltf.userData?.vrm), 'cancelled:', cancelled);
        if (cancelled) return;
        const loaded = gltf.userData.vrm as VRM | undefined;
        if (!loaded) {
          onMissingOrError('Loaded GLTF does not contain a valid VRM payload.');
          return;
        }
        try {
          VRMUtils.removeUnnecessaryVertices(gltf.scene);
        } catch (e) {
          console.warn('[MIKEY3D] removeUnnecessaryVertices skipped:', e);
        }
        try {
          VRMUtils.rotateVRM0(loaded);
        } catch (e) {
          console.warn('[MIKEY3D] rotateVRM0 skipped:', e);
        }
        loaded.scene.traverse((obj) => {
          obj.frustumCulled = false;
        });
        loaded.scene.updateMatrixWorld(true);
        const headNode = loaded.humanoid?.getNormalizedBoneNode(VRMHumanBoneName.Head);
        if (headNode) {
          const wp = new THREE.Vector3();
          headNode.getWorldPosition(wp);
          console.log('[MIKEY3D] head world pos:', wp.x.toFixed(3), wp.y.toFixed(3), wp.z.toFixed(3));
          if (Number.isFinite(wp.y) && wp.y > 0.3) {
            setFocusY(wp.y - 0.11);
          }
        }
        exprCtrl.reset();
        setVrm(loaded);
        const presets = loaded.expressionManager
          ? Object.keys(loaded.expressionManager.expressionMap ?? {})
          : [];
        console.log('[MIKEY3D] VRM ready, presets:', presets);
        (window as unknown as { __MIKEY_VRM_READY__?: boolean }).__MIKEY_VRM_READY__ = true;
        onLoaded({
          name: (loaded.meta as { name?: string; title?: string } | undefined)?.name
            ?? (loaded.meta as { title?: string } | undefined)?.title
            ?? 'MIKEY VRM',
          presets,
        });
      },
      (prog) => {
        if (prog.total) {
          console.log('[MIKEY3D] progress:', Math.round((prog.loaded / prog.total) * 100) + '%');
        }
      },
      (err) => {
        console.error('[MIKEY3D] VRM load error:', err);
        if (!cancelled) {
          setVrm(null);
          onMissingOrError(
            err instanceof Error ? `Failed to load VRM: ${err.message}` : 'VRM model file not found at configured path.'
          );
        }
      },
    );

    return () => {
      cancelled = true;
      if (vrm) {
        scene.remove(vrm.scene);
        VRMUtils.deepDispose(vrm.scene);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [vrmUrl]);

  useFrame((_, delta) => {
    const dt = Math.min(0.05, delta);

    // Subtle holographic diamond crystal rings behind the 3D character
    if (holoRingRef.current) {
      holoRingRef.current.rotation.z += dt * (bridge.speaking ? 0.55 : 0.16);
    }
    if (holoRing2Ref.current) {
      holoRing2Ref.current.rotation.z -= dt * (bridge.state === 'THINKING' ? 0.85 : 0.24);
    }
    if (crystalGroupRef.current) {
      crystalGroupRef.current.rotation.z += dt * (bridge.speaking ? 0.28 : 0.09);
      const pulse = 1 + (bridge.muted ? 0 : bridge.amp * 0.045);
      crystalGroupRef.current.scale.setScalar(pulse);
    }
    if (crystalShardsRef.current) {
      crystalShardsRef.current.children.forEach((child, idx) => {
        child.rotation.y += dt * (0.45 + idx * 0.08);
      });
    }

    if (!vrm) return;
    const emotion: AvatarEmotion = inferEmotionFromContext(
      bridge.state,
      bridge.speaking,
      bridge.muted,
      bridge.emotion,
      bridge.lastTranscript,
    );

    exprCtrl.update(vrm, dt, emotion, bridge.muted, bridge.state === 'SLEEPING');
    lipCtrl.update(vrm, dt, bridge.speaking, bridge.muted, bridge.amp, bridge.vOpen, bridge.vWide);
    animCtrl.update(
      vrm,
      dt,
      bridge.state,
      bridge.speaking,
      bridge.muted,
      bridge.amp,
      emotion,
      bridge.gesture,
      pointerRef.current,
    );
  });

  const ringColor = bridge.muted ? '#e06c75' : bridge.speaking ? '#87ceeb' : '#00d9ff';

  return (
    <>
      <ambientLight intensity={0.64} color="#eef7ff" />
      <hemisphereLight args={['#eaf8ff', '#080d18', 0.68]} />
      <directionalLight position={[1.4, 2.2, 2.0]} intensity={1.06} color="#f7fbff" />
      <directionalLight position={[-1.2, 1.0, 1.5]} intensity={0.44} color="#bfefff" />
      {/* Light Sky Blue & Cyan rim lights matching diamond crystal HUD */}
      <pointLight position={[-1.6, 1.5, -0.8]} intensity={2.2 + bridge.amp * 1.4} color="#87ceeb" />
      <pointLight position={[1.6, 1.4, -0.6]} intensity={2.0 + bridge.amp * 1.2} color="#00d9ff" />

      {/* Backdrop glowing diamond crystal rings & faceted crystal geometry behind character */}
      <mesh ref={holoRingRef} position={[0, focusY, -0.46]}>
        <ringGeometry args={[0.37, 0.382, 96]} />
        <meshBasicMaterial color="#00d9ff" transparent opacity={0.55} side={THREE.DoubleSide} />
      </mesh>
      <mesh ref={holoRing2Ref} position={[0, focusY, -0.52]}>
        <ringGeometry args={[0.445, 0.454, 96]} />
        <meshBasicMaterial color={ringColor} transparent opacity={0.38} side={THREE.DoubleSide} />
      </mesh>

      <group ref={crystalGroupRef} position={[0, focusY, -0.56]}>
        {/* Outer diamond crystal ring frame */}
        <mesh>
          <ringGeometry args={[0.495, 0.502, 8]} />
          <meshBasicMaterial color="#bfefff" transparent opacity={0.28} side={THREE.DoubleSide} />
        </mesh>
        {/* Inner rotated diamond crystal lattice */}
        <mesh rotation={[0, 0, Math.PI / 4]}>
          <ringGeometry args={[0.32, 0.327, 4]} />
          <meshBasicMaterial color="#eaf8ff" transparent opacity={0.22} side={THREE.DoubleSide} />
        </mesh>
      </group>

      {/* Floating 3D diamond crystal shards framing left/right of the ring */}
      <group ref={crystalShardsRef} position={[0, focusY, -0.48]}>
        {[
          [-0.47, 0.04, 0.042, '#00d9ff'],
          [0.47, 0.04, 0.042, '#00d9ff'],
          [-0.36, 0.30, 0.030, '#87ceeb'],
          [0.36, 0.30, 0.030, '#87ceeb'],
          [0.0, 0.47, 0.028, '#eaf8ff'],
        ].map(([x, y, sz, col], idx) => (
          <mesh key={idx} position={[Number(x), Number(y), 0]} scale={[0.72, 1.38, 0.72]}>
            <octahedronGeometry args={[Number(sz), 0]} />
            <meshStandardMaterial
              color="#eaf8ff"
              emissive={String(col)}
              emissiveIntensity={0.85}
              transparent
              opacity={0.78}
              roughness={0.12}
              metalness={0.25}
            />
          </mesh>
        ))}
      </group>

      {/* Base diamond crystal halo ring beneath character */}
      <mesh position={[0, focusY - 0.34, -0.20]} rotation={[-Math.PI / 2.25, 0, 0]}>
        <ringGeometry args={[0.30, 0.345, 72]} />
        <meshBasicMaterial color="#00d9ff" transparent opacity={0.26} side={THREE.DoubleSide} />
      </mesh>

      {vrm ? <primitive object={vrm.scene} /> : <HoloVRMPlaceholder bridge={bridge} />}
    </>
  );
};

export interface MIKEYAvatar3DProps {
  bridge: AvatarBridgeState;
  onSelectVrmFile?: (file: File) => void;
  onBrowseVrm?: () => void;
}

export const MIKEYAvatar3D: React.FC<MIKEYAvatar3DProps> = ({
  bridge,
  onSelectVrmFile,
  onBrowseVrm,
}) => {
  const [modelMeta, setModelMeta] = useState<{ name: string; presets: string[] } | null>(null);
  const [missingMsg, setMissingMsg] = useState<string>('');
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const pointerRef = useRef<PointerGaze>({ x: 0, y: 0, active: false });

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const nx = ((e.clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1;
    const ny = -(((e.clientY - rect.top) / Math.max(1, rect.height)) * 2 - 1);
    pointerRef.current = { x: nx, y: ny, active: true };
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragOver(false);
    const f = e.dataTransfer.files?.[0];
    if (f && f.name.toLowerCase().endsWith('.vrm') && onSelectVrmFile) {
      onSelectVrmFile(f);
    }
  };

  return (
    <div
      className="relative w-full h-full overflow-hidden bg-transparent"
      onPointerMove={handlePointerMove}
      onPointerLeave={() => {
        pointerRef.current.active = false;
      }}
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={handleDrop}
    >
      <Canvas
        gl={{ alpha: true, antialias: true, powerPreference: 'high-performance' }}
        dpr={[1, 2]}
        camera={{ fov: 30, near: 0.1, far: 25 }}
        style={{ background: 'transparent' }}
      >
        <VRMCharacterRig
          bridge={bridge}
          vrmUrl={bridge.vrmUrl}
          pointerRef={pointerRef}
          onLoaded={(meta) => {
            setModelMeta(meta);
            setMissingMsg('');
          }}
          onMissingOrError={(reason) => {
            setModelMeta(null);
            setMissingMsg(reason);
          }}
        />
      </Canvas>

      {/* Honest VRM asset loader prompt when no .vrm file is present */}
      <AnimatePresence>
        {!modelMeta && missingMsg && (
          <motion.div
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 8 }}
            className="pointer-events-auto absolute inset-x-4 bottom-4 flex flex-col items-center gap-2 rounded-lg border border-sky-400/40 bg-[#101827]/85 px-4 py-3 text-center backdrop-blur-md"
          >
            <div className="text-[11px] font-semibold tracking-[0.18em] text-sky-300 uppercase">
              VRM 3D Model Required
            </div>
            <p className="max-w-sm text-[11px] leading-relaxed text-sky-100/80">
              {missingMsg || 'VRM rig pipeline ready.'} Place your anime female VRM model at{' '}
              <code className="rounded bg-sky-950/70 px-1.5 py-0.5 text-cyan-300">
                config/mikey.vrm
              </code>{' '}
              or drop a <code className="text-cyan-300">.vrm</code> file here.
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => (onBrowseVrm ? onBrowseVrm() : fileInputRef.current?.click())}
                className="rounded border border-sky-400/70 bg-sky-400/20 px-3 py-1 text-[11px] font-semibold tracking-wider text-sky-100 transition hover:bg-sky-400/35"
              >
                LOAD .VRM MODEL
              </button>
              <input
                ref={fileInputRef}
                type="file"
                accept=".vrm"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f && onSelectVrmFile) onSelectVrmFile(f);
                }}
              />
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {dragOver && (
        <div className="pointer-events-none absolute inset-2 flex items-center justify-center rounded-lg border-2 border-dashed border-cyan-400 bg-[#101827]/50 text-xs font-semibold tracking-widest text-cyan-200">
          DROP .VRM CHARACTER MODEL
        </div>
      )}
    </div>
  );
};
