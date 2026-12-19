export type AssistantState =
  | 'INITIALISING'
  | 'IDLE'
  | 'LISTENING'
  | 'THINKING'
  | 'PROCESSING'
  | 'SPEAKING'
  | 'MUTED'
  | 'SLEEPING';

export type AvatarEmotion =
  | 'idle'
  | 'happy'
  | 'smiling'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'excited'
  | 'sad'
  | 'angry'
  | 'confused'
  | 'surprised'
  | 'shy'
  | 'supportive';

export type HandGesture =
  | 'none'
  | 'open_palm'
  | 'thumbs_up'
  | 'peace'
  | 'wave'
  | 'closed_fist'
  | 'pointing';

export interface AvatarBridgeState {
  state: AssistantState;
  speaking: boolean;
  muted: boolean;
  amp: number;
  vOpen: number | null;
  vWide: number;
  emotion: AvatarEmotion;
  gesture: HandGesture;
  vrmUrl: string | null;
  gesturesEnabled: boolean;
  lastTranscript?: string;
}

export interface PointerGaze {
  x: number; // -1..1
  y: number; // -1..1
  active: boolean;
}
