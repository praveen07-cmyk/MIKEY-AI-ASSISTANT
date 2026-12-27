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
  const { scene, camera, size } = useThree();
  const [vrm, setVrm] = useState<VRM | null>(null);
  const animCtrl = useMemo(() => new AvatarAnimationController(), []);
  const exprCtrl = useMemo(() => new AvatarExpressionController(), []);
  const lipCtrl = useMemo(() => new AvatarLipSyncController(), []);
  const holoRingRef = useRef<THREE.Mesh>(null);
  const holoRing2Ref = useRef<THREE.Mesh>(null);
  const holoRing3Ref = useRef<THREE.Mesh>(null);
  const crystalGroupRef = useRef<THREE.Group>(null);
  const crystalShardsRef = useRef<THREE.Group>(null);
  const starFieldRef = useRef<THREE.Points>(null);

  const [focusY, setFocusY] = useState(1.24);

  // Lightweight ambient crystal-dust starfield (single draw call, 72 points)
  const starPositions = useMemo(() => {
    const count = 72;
    const arr = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      // Distribute around an outer halo annulus so particles never obscure the face
      const angle = (i / count) * Math.PI * 2 + (i % 5) * 0.37;
      const radius = 0.42 + ((i * 73) % 100) / 100 * 0.58;
      arr[i * 3] = Math.cos(angle) * radius;
      arr[i * 3 + 1] = (((i * 41) % 100) / 100 - 0.5) * 0.95;
      arr[i * 3 + 2] = -0.35 - ((i * 29) % 100) / 100 * 0.55;
    }
    return arr;
  }, []);

  const shardSpecs = useMemo(
    () =>
      [
        [-0.49, 0.06, 0.044, '#00e5ff'],
        [0.49, 0.06, 0.044, '#00e5ff'],
        [-0.38, 0.32, 0.032, '#87ceeb'],
        [0.38, 0.32, 0.032, '#87ceeb'],
        [-0.34, -0.22, 0.026, '#7ceeff'],
        [0.34, -0.22, 0.026, '#7ceeff'],
        [0.0, 0.49, 0.030, '#eaf8ff'],
      ] as const,
    [],
  );

  // Frame camera toward upper body / bust portrait cleanly with headroom.
  // On narrow portrait viewports (e.g. 390x844), pull back proportionally so
  // outer crystal rings and braided hair stay visible without changing desktop/tablet.
  useEffect(() => {
    const aspect = size.height > 0 ? size.width / size.height : 1.6;
    const z = aspect < 0.65 ? Math.min(2.45, 1.48 * (0.68 / Math.max(0.35, aspect))) : 1.48;
    camera.position.set(0, focusY + 0.05, z);
    camera.lookAt(0, focusY - 0.02, 0);
  }, [camera, focusY, size.width, size.height]);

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
          const mesh = obj as THREE.Mesh;
          if (!mesh.isMesh || !mesh.material) return;
          const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
          mats.forEach((raw) => {
            const m = raw as THREE.Material & Record<string, unknown>;
            // Crisp anisotropic filtering on all character textures (eyes, hair strands, outfit)
            const texKeys = [
              'map', 'normalMap', 'roughnessMap', 'metalnessMap',
              'emissiveMap', 'shadeMultiplyTexture', 'rimMultiplyTexture', 'matcapTexture',
            ];
            for (const k of texKeys) {
              const t = m[k] as THREE.Texture | undefined;
              if (t && t.isTexture) {
                t.anisotropy = 8;
                t.needsUpdate = true;
              }
            }
            // Gently deepen MToon/Standard overbright diffuse response so skin & white dress keep detail
            const col = m.color as THREE.Color | undefined;
            if (col && col.isColor) {
              col.multiplyScalar(0.90);
            }
            // Soften excessive emissive wash on MToon materials
            if (typeof m.emissiveIntensity === 'number' && m.emissiveIntensity > 0.35) {
              m.emissiveIntensity *= 0.65;
            }
            raw.needsUpdate = true;
          });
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
    const t = performance.now() * 0.001;
    if (holoRingRef.current) {
      holoRingRef.current.rotation.z += dt * (bridge.speaking ? 0.52 : 0.14);
    }
    if (holoRing2Ref.current) {
      holoRing2Ref.current.rotation.z -= dt * (bridge.state === 'THINKING' ? 0.80 : 0.20);
    }
    if (holoRing3Ref.current) {
      holoRing3Ref.current.rotation.z += dt * (bridge.state === 'THINKING' ? 0.35 : 0.08);
    }
    if (crystalGroupRef.current) {
      crystalGroupRef.current.rotation.z += dt * (bridge.speaking ? 0.24 : 0.08);
      const pulse = 1 + Math.sin(t * 1.1) * 0.012 + (bridge.muted ? 0 : bridge.amp * 0.04);
      crystalGroupRef.current.scale.setScalar(pulse);
    }
    if (crystalShardsRef.current) {
      crystalShardsRef.current.children.forEach((child, idx) => {
        child.rotation.y += dt * (0.42 + idx * 0.07);
        const baseY = shardSpecs[idx]?.[1] ?? 0;
        child.position.y = baseY + Math.sin(t * 1.35 + idx * 1.05) * 0.018;
      });
    }
    if (starFieldRef.current) {
      starFieldRef.current.rotation.z += dt * 0.025;
      starFieldRef.current.rotation.y = Math.sin(t * 0.22) * 0.05;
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

  const ringColor = bridge.muted
    ? '#e06c75'
    : bridge.state === 'THINKING'
      ? '#38bdf8'
      : bridge.speaking
        ? '#7ceeff'
        : '#00d9ff';

  return (
    <>
      {/* Calibrated anime-game MToon lighting: rich skin tones, crisp sapphire eyes, zero blowout */}
      <ambientLight intensity={0.24} color="#f5ebe4" />
      <hemisphereLight args={['#f0f5ff', '#1c2438', 0.30]} />
      <directionalLight position={[1.45, 2.05, 1.9]} intensity={0.86} color="#fff1e3" />
      <directionalLight position={[-1.35, 0.95, 1.35]} intensity={0.22} color="#c2ddff" />
      <pointLight position={[-1.55, 1.50, -0.82]} intensity={0.70 + bridge.amp * 0.45} color="#67e8f9" />
      <pointLight position={[1.55, 1.42, -0.68]} intensity={0.62 + bridge.amp * 0.35} color="#38bdf8" />

      {/* Backdrop layered glowing holographic crystal rings */}
      <mesh ref={holoRingRef} position={[0, focusY, -0.46]}>
        <ringGeometry args={[0.37, 0.382, 96]} />
        <meshBasicMaterial color="#00d9ff" transparent opacity={0.58} side={THREE.DoubleSide} />
      </mesh>
      <mesh ref={holoRing2Ref} position={[0, focusY, -0.52]}>
        <ringGeometry args={[0.445, 0.455, 96]} />
        <meshBasicMaterial color={ringColor} transparent opacity={0.42} side={THREE.DoubleSide} />
      </mesh>
      <mesh ref={holoRing3Ref} position={[0, focusY, -0.62]}>
        <ringGeometry args={[0.56, 0.568, 128]} />
        <meshBasicMaterial color="#7ceeff" transparent opacity={0.22} side={THREE.DoubleSide} />
      </mesh>

      <group ref={crystalGroupRef} position={[0, focusY, -0.56]}>
        {/* Outer octagonal crystal ring frame */}
        <mesh>
          <ringGeometry args={[0.495, 0.503, 8]} />
          <meshBasicMaterial color="#bfefff" transparent opacity={0.30} side={THREE.DoubleSide} />
        </mesh>
        {/* Inner rotated diamond crystal lattice */}
        <mesh rotation={[0, 0, Math.PI / 4]}>
          <ringGeometry args={[0.32, 0.328, 4]} />
          <meshBasicMaterial color="#eaf8ff" transparent opacity={0.24} side={THREE.DoubleSide} />
        </mesh>
      </group>

      {/* Ambient luminous crystal dust particles (single draw call) */}
      <points ref={starFieldRef} position={[0, focusY, 0]}>
        <bufferGeometry>
          <bufferAttribute
            attach="attributes-position"
            count={starPositions.length / 3}
            array={starPositions}
            itemSize={3}
          />
        </bufferGeometry>
        <pointsMaterial
          color="#bfefff"
          size={0.016}
          sizeAttenuation
          transparent
          opacity={0.62}
          depthWrite={false}
        />
      </points>

      {/* Floating 3D diamond crystal shards with gentle vertical bob */}
      <group ref={crystalShardsRef} position={[0, focusY, -0.48]}>
        {shardSpecs.map(([x, y, sz, col], idx) => (
          <mesh key={idx} position={[x, y, 0]} scale={[0.72, 1.38, 0.72]}>
            <octahedronGeometry args={[sz, 0]} />
            <meshStandardMaterial
              color="#eaf8ff"
              emissive={col}
              emissiveIntensity={0.92}
              transparent
              opacity={0.82}
              roughness={0.1}
              metalness={0.28}
            />
          </mesh>
        ))}
      </group>

      {/* Concentric diamond crystal base halo rings beneath character */}
      <mesh position={[0, focusY - 0.34, -0.20]} rotation={[-Math.PI / 2.25, 0, 0]}>
        <ringGeometry args={[0.30, 0.345, 72]} />
        <meshBasicMaterial color="#00d9ff" transparent opacity={0.28} side={THREE.DoubleSide} />
      </mesh>
      <mesh position={[0, focusY - 0.345, -0.20]} rotation={[-Math.PI / 2.25, 0, 0]}>
        <ringGeometry args={[0.42, 0.432, 72]} />
        <meshBasicMaterial color="#87ceeb" transparent opacity={0.18} side={THREE.DoubleSide} />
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
      {/* Zero-draw-call subtle icy-cyan radial aura behind the character */}
      <div
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            'radial-gradient(circle at 50% 44%, rgba(0, 217, 255, 0.14) 0%, rgba(14, 38, 68, 0.08) 42%, rgba(6, 13, 26, 0) 72%)',
        }}
      />
      <Canvas
        gl={{
          alpha: true,
          antialias: true,
          powerPreference: 'high-performance',
          toneMapping: THREE.ACESFilmicToneMapping,
          toneMappingExposure: 0.84,
        }}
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
