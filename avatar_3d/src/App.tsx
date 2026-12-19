import React, { useEffect, useRef, useState } from 'react';
import { MIKEYAvatar3D } from './components/MIKEYAvatar3D';
import type { AvatarGestureController } from './controllers/AvatarGestureController';
import { AvatarBridgeState, HandGesture } from './types/avatar';

declare global {
  interface Window {
    __MIKEY_BRIDGE__?: {
      updateState: (patch: Partial<AvatarBridgeState>) => void;
    };
    __MIKEY_QT__?: {
      onGesture?: (gesture: string) => void;
      requestVrmPicker?: () => void;
    };
  }
}

const DEFAULT_STATE: AvatarBridgeState = {
  state: 'LISTENING',
  speaking: false,
  muted: false,
  amp: 0,
  vOpen: null,
  vWide: 0.5,
  emotion: 'idle',
  gesture: 'none',
  vrmUrl: './vrm/mikey.vrm',
  gesturesEnabled: false,
  lastTranscript: '',
};

export function App() {
  const [bridge, setBridge] = useState<AvatarBridgeState>(DEFAULT_STATE);
  const gestureCtrlRef = useRef<AvatarGestureController | null>(null);
  const gestureTimeoutRef = useRef<number | null>(null);

  // Expose live update hook for PyQt6 QWebEngineView / WebSocket bridge
  useEffect(() => {
    window.__MIKEY_BRIDGE__ = {
      updateState: (patch) => {
        setBridge((prev) => ({ ...prev, ...patch }));
      },
    };
    return () => {
      delete window.__MIKEY_BRIDGE__;
    };
  }, []);

  // Poll host state endpoint when served by MIKEY's local server
  useEffect(() => {
    let alive = true;
    const params = new URLSearchParams(window.location.search);
    const vrmParam = params.get('vrm');
    if (vrmParam) {
      setBridge((prev) => ({ ...prev, vrmUrl: vrmParam }));
    }

    const wsPort = params.get('ws');
    if (!wsPort) return;
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(`ws://127.0.0.1:${wsPort}/ws`);
      ws.onmessage = (ev) => {
        if (!alive) return;
        try {
          const msg = JSON.parse(ev.data);
          setBridge((prev) => ({ ...prev, ...msg }));
        } catch {
          // ignore
        }
      };
    } catch {
      // ignore
    }
    return () => {
      alive = false;
      ws?.close();
    };
  }, []);

  // Opt-in MediaPipe Hands webcam gesture recognition (browser mode)
  useEffect(() => {
    if (!bridge.gesturesEnabled) {
      gestureCtrlRef.current?.stop();
      gestureCtrlRef.current = null;
      return;
    }
    // If Python host handles MediaPipe directly, skip duplicate browser webcam capture
    const params = new URLSearchParams(window.location.search);
    if (params.get('host_gestures') === '1') return;

    let cancelled = false;
    void import('./controllers/AvatarGestureController').then(({ AvatarGestureController: Ctrl }) => {
      if (cancelled) return;
      const ctrl = new Ctrl();
      gestureCtrlRef.current = ctrl;
      void ctrl.start((g: HandGesture) => {
        setBridge((prev) => ({ ...prev, gesture: g }));
        if (gestureTimeoutRef.current) window.clearTimeout(gestureTimeoutRef.current);
        gestureTimeoutRef.current = window.setTimeout(() => {
          setBridge((prev) => ({ ...prev, gesture: 'none' }));
        }, 1800);
        window.__MIKEY_QT__?.onGesture?.(g);
      });
    });

    return () => {
      cancelled = true;
      gestureCtrlRef.current?.stop();
      gestureCtrlRef.current = null;
      if (gestureTimeoutRef.current) window.clearTimeout(gestureTimeoutRef.current);
    };
  }, [bridge.gesturesEnabled]);

  const handleSelectVrmFile = (file: File) => {
    const blobUrl = URL.createObjectURL(file);
    setBridge((prev) => ({ ...prev, vrmUrl: blobUrl }));
  };

  return (
    <div className="w-screen h-screen bg-transparent">
      <MIKEYAvatar3D
        bridge={bridge}
        onSelectVrmFile={handleSelectVrmFile}
        onBrowseVrm={window.__MIKEY_QT__?.requestVrmPicker}
      />
    </div>
  );
}

export default App;
