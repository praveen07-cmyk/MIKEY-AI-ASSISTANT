"""
core/owner_security.py — Local Owner-Only Security & Authentication System.

All biometric processing, PIN hashing, recovery key verification, and vault
encryption happen 100% locally on this machine. No voice samples, face frames,
biometric embeddings, or credentials are ever sent to external services or
stored in plaintext.

IMPORTANT SECURITY NOTE:
Biometric authentication (speaker verification and webcam face recognition)
is NOT 100% foolproof. It is intentionally combined with an owner PIN /
passphrase (hashed with scrypt), a one-time recovery key, lockout on repeated
failures, auto-lock on workstation lock / idle timeout, and MIKEY's existing
human-in-the-loop confirmation gate (`core/confirm.py`) for irreversible
actions.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np

try:
    from cryptography.fernet import Fernet, InvalidToken
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    HAVE_CRYPTO = True
except Exception:  # pragma: no cover
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment,misc]
    hashes = None  # type: ignore[assignment]
    PBKDF2HMAC = None  # type: ignore[assignment]
    HAVE_CRYPTO = False

try:
    import cv2
    HAVE_CV2 = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]
    HAVE_CV2 = False


# ── Constants ────────────────────────────────────────────────────────────────

DENIED_RESPONSE = "Access denied. I can only assist my authorized owner."

# Tools that touch the laptop, personal files, projects, messaging, screen, or
# camera. Blocked strictly whenever owner security is active and locked.
PRIVILEGED_TOOLS = frozenset({
    "computer_control",
    "computer_settings",
    "desktop",
    "file_controller",
    "file_processor",
    "open_app",
    "browser_control",
    "send_message",
    "whatsapp_call",
    "dev_agent",
    "code_helper",
    "project_reviewer",
    "screen_process",
    "close_camera",
    "shutdown_jarvis",
    "recall_memory",
    "save_memory",
    "undo",
    "game_updater",
    "routines",
    "background_tasks",
})

# Sensitivity -> (voice_threshold, face_threshold)
SENSITIVITY_THRESHOLDS: dict[str, tuple[float, float]] = {
    "low":    (0.68, 0.58),
    "medium": (0.78, 0.68),
    "high":   (0.86, 0.78),
}

# Re-auth grey zone width below the threshold.
REAUTH_MARGIN = 0.09

MAX_FAILED_ATTEMPTS = 5
BASE_LOCKOUT_SECONDS = 60.0
MAX_LOCKOUT_SECONDS = 900.0


def _default_config_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config"
    return Path(__file__).resolve().parent.parent / "config"


@dataclass
class AuthResult:
    ok: bool
    status: str  # "ok" | "denied" | "reauth" | "locked" | "replay_suspected" | "no_speech" | "no_face" | "error"
    message: str
    confidence: float = 0.0
    replay_risk: float = 0.0
    method: str = ""
    details: dict = field(default_factory=dict)


# ── Password / Recovery Hashing (scrypt) ─────────────────────────────────────

def _hash_secret(secret: str, salt: Optional[bytes] = None) -> dict:
    """Hash a PIN/passphrase or recovery key with scrypt."""
    raw = (secret or "").encode("utf-8")
    salt_b = salt if salt is not None else os.urandom(16)
    digest = hashlib.scrypt(raw, salt=salt_b, n=2**14, r=8, p=1, dklen=32)
    return {
        "salt": base64.b64encode(salt_b).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
        "alg": "scrypt-16384-8-1",
    }


def _verify_secret(secret: str, stored: Optional[dict]) -> bool:
    if not stored or not isinstance(stored, dict):
        return False
    try:
        salt_b = base64.b64decode(stored["salt"])
        expected = base64.b64decode(stored["hash"])
        actual = hashlib.scrypt(
            (secret or "").encode("utf-8"),
            salt=salt_b, n=2**14, r=8, p=1, dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _generate_recovery_key() -> str:
    """Generate a readable, high-entropy one-time owner recovery key."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    groups = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    return "MIKEY-" + "-".join(groups)


# ── Encrypted Local Biometric Vault ──────────────────────────────────────────

class EncryptedOwnerVault:
    """Stores owner PIN hash, recovery key hash, and biometric templates in an
    encrypted local file (`config/owner_security.enc`)."""

    def __init__(self, config_dir: Optional[Path] = None):
        self.config_dir = Path(config_dir) if config_dir else _default_config_dir()
        self.vault_path = self.config_dir / "owner_security.enc"
        self.salt_path = self.config_dir / "owner_security.salt"
        self.key_path = self.config_dir / ".owner_key.bin"
        self._lock = threading.RLock()

    def _ensure_dir(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)

    def _derive_fernet(self) -> "Fernet":
        if not HAVE_CRYPTO:
            raise RuntimeError("cryptography package is required for encrypted vault.")
        self._ensure_dir()
        if not self.salt_path.exists():
            self.salt_path.write_bytes(os.urandom(32))
            self._restrict_file(self.salt_path)
        salt = self.salt_path.read_bytes()

        if not self.key_path.exists():
            self.key_path.write_bytes(os.urandom(32))
            self._restrict_file(self.key_path)
        local_secret = self.key_path.read_bytes()

        # Bind key material to this machine/user context so the encrypted vault
        # file alone cannot be decrypted if copied elsewhere.
        host_ctx = (
            os.environ.get("COMPUTERNAME", "")
            + "|"
            + os.environ.get("USERNAME", os.environ.get("USER", ""))
        ).encode("utf-8")
        material = hashlib.sha256(local_secret + b"|" + host_ctx).digest()

        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=200_000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(material))
        return Fernet(key)

    @staticmethod
    def _restrict_file(path: Path) -> None:
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass

    def load(self) -> dict:
        with self._lock:
            if not self.vault_path.exists():
                return {}
            try:
                f = self._derive_fernet()
                raw = f.decrypt(self.vault_path.read_bytes())
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except (InvalidToken, OSError, ValueError) as e:
                print(f"[Security] Vault read error: {e}")
                return {}

    def save(self, data: dict) -> None:
        with self._lock:
            self._ensure_dir()
            f = self._derive_fernet()
            payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
            encrypted = f.encrypt(payload)
            tmp = self.vault_path.with_name(self.vault_path.name + ".tmp")
            tmp.write_bytes(encrypted)
            self._restrict_file(tmp)
            os.replace(tmp, self.vault_path)
            self._restrict_file(self.vault_path)

    def clear(self) -> None:
        with self._lock:
            for p in (self.vault_path, self.salt_path, self.key_path):
                try:
                    if p.exists():
                        p.unlink()
                except Exception:
                    pass


# ── Voice Feature Extraction & Anti-Replay Heuristics (Pure NumPy) ───────────

def _hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (10.0 ** (np.asarray(mel, dtype=np.float64) / 2595.0) - 1.0)


def _mel_filterbank(num_filters: int, nfft: int, sr: int,
                    fmin: float = 80.0, fmax: float = 7600.0) -> np.ndarray:
    fmax = min(fmax, sr * 0.49)
    mel_pts = np.linspace(_hz_to_mel(fmin), _hz_to_mel(fmax), num_filters + 2)
    hz_pts = _mel_to_hz(mel_pts)
    bins = np.floor((nfft + 1) * hz_pts / sr).astype(int)
    bins = np.clip(bins, 0, nfft // 2)
    fb = np.zeros((num_filters, nfft // 2 + 1), dtype=np.float64)
    for m in range(1, num_filters + 1):
        left, center, right = bins[m - 1], bins[m], bins[m + 1]
        if center == left:
            center += 1
        if right <= center:
            right = center + 1
        for k in range(left, min(center, fb.shape[1])):
            fb[m - 1, k] = (k - left) / max(1, (center - left))
        for k in range(center, min(right, fb.shape[1])):
            fb[m - 1, k] = (right - k) / max(1, (right - center))
    return fb


def _dct_matrix(num_cepstra: int, num_filters: int) -> np.ndarray:
    n = np.arange(num_filters, dtype=np.float64)
    k = np.arange(1, num_cepstra + 1, dtype=np.float64)[:, None]
    return np.cos(np.pi * k * (2 * n + 1) / (2 * num_filters))


def normalize_audio_pcm(audio: np.ndarray) -> np.ndarray:
    """Convert int16 or float PCM to mono float64 in [-1.0, 1.0]."""
    arr = np.asarray(audio)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    if arr.dtype == np.int16:
        return arr.astype(np.float64) / 32768.0
    arr = arr.astype(np.float64)
    peak = np.max(np.abs(arr)) if arr.size else 0.0
    if peak > 1.0:
        arr = arr / peak
    return arr


def extract_voice_embedding(
    audio: np.ndarray,
    sample_rate: int = 16000,
) -> tuple[Optional[np.ndarray], dict]:
    """Extract a speaker-characteristics embedding (NOT speech-to-text).

    Combines MFCCs (1-16), delta MFCCs, autocorrelation pitch proxy, spectral
    centroid/bandwidth/rolloff, and zero-crossing rate across voiced frames.
    Also returns best-effort replay/recording heuristic metrics.
    """
    sig = normalize_audio_pcm(audio)
    if sig.size < int(sample_rate * 0.35):
        return None, {"reason": "too_short"}

    # DC offset removal & pre-emphasis
    sig = sig - np.mean(sig)
    pre = np.append(sig[0], sig[1:] - 0.97 * sig[:-1])

    frame_len = max(256, int(0.025 * sample_rate))
    hop_len = max(128, int(0.010 * sample_rate))
    nfft = 1
    while nfft < frame_len:
        nfft *= 2

    if pre.size < frame_len:
        return None, {"reason": "too_short"}

    num_frames = 1 + (pre.size - frame_len) // hop_len
    idx = np.arange(frame_len)[None, :] + np.arange(num_frames)[:, None] * hop_len
    frames = pre[idx]
    raw_frames = sig[idx]

    # Energy-based VAD (keep voiced frames only)
    energies = np.mean(raw_frames ** 2, axis=1) + 1e-12
    rms_all = np.sqrt(energies)
    peak_rms = float(np.percentile(rms_all, 95))
    if peak_rms < 0.008:
        return None, {"reason": "silence", "peak_rms": round(peak_rms, 5)}

    vad_thresh = max(0.006, peak_rms * 0.18)
    voiced_mask = rms_all >= vad_thresh
    if int(np.sum(voiced_mask)) < 8:
        return None, {"reason": "insufficient_voice", "voiced_frames": int(np.sum(voiced_mask))}

    v_frames = frames[voiced_mask]
    v_raw = raw_frames[voiced_mask]
    v_energies = energies[voiced_mask]

    # Window + power spectrum
    win = np.hanning(frame_len)
    spec = np.abs(np.fft.rfft(v_frames * win, n=nfft))
    pow_spec = (spec ** 2) / nfft
    freqs = np.fft.rfftfreq(nfft, d=1.0 / sample_rate)

    # Mel filterbank -> log energies -> MFCC 1..16
    num_filters = 26
    num_mfcc = 16
    fb = _mel_filterbank(num_filters, nfft, sample_rate)
    mel_e = np.dot(pow_spec, fb.T)
    log_mel = np.log(np.maximum(mel_e, 1e-10))
    dct = _dct_matrix(num_mfcc, num_filters)
    mfcc = np.dot(log_mel, dct.T)

    # First-order delta MFCCs
    if mfcc.shape[0] >= 3:
        delta = np.zeros_like(mfcc)
        delta[1:-1] = (mfcc[2:] - mfcc[:-2]) * 0.5
        delta[0] = mfcc[1] - mfcc[0]
        delta[-1] = mfcc[-1] - mfcc[-2]
    else:
        delta = np.zeros_like(mfcc)

    # Spectral descriptors
    spec_sum = np.sum(spec, axis=1) + 1e-12
    centroid = np.sum(spec * freqs[None, :], axis=1) / spec_sum
    bandwidth = np.sqrt(np.sum(spec * ((freqs[None, :] - centroid[:, None]) ** 2), axis=1) / spec_sum)
    cumsum = np.cumsum(spec, axis=1)
    rolloff_idx = np.argmax(cumsum >= (0.85 * spec_sum[:, None]), axis=1)
    rolloff = freqs[rolloff_idx]
    zcr = np.mean(np.abs(np.diff(np.sign(v_raw), axis=1)) > 0, axis=1)

    # Pitch proxy via autocorrelation (70 Hz - 400 Hz)
    min_lag = max(1, int(sample_rate / 400.0))
    max_lag = min(frame_len - 2, int(sample_rate / 70.0))
    f0_vals = []
    for row in v_raw[::2]:  # stride 2 for speed
        r = row - np.mean(row)
        ac = np.correlate(r, r, mode="full")[frame_len - 1:]
        if ac[0] <= 1e-8 or max_lag <= min_lag:
            continue
        seg = ac[min_lag:max_lag]
        peak_i = int(np.argmax(seg))
        if seg[peak_i] > 0.25 * ac[0]:
            f0_vals.append(sample_rate / float(min_lag + peak_i))
    if f0_vals:
        f0_arr = np.asarray(f0_vals, dtype=np.float64)
        f0_mean = float(np.mean(f0_arr)) / 400.0
        f0_std = float(np.std(f0_arr)) / 200.0
    else:
        f0_mean, f0_std = 0.0, 0.0

    # Assemble fixed-length speaker vector
    nyq = max(1.0, sample_rate * 0.5)
    feats = np.concatenate([
        np.mean(mfcc, axis=0),
        np.std(mfcc, axis=0) * 0.65,
        np.mean(delta, axis=0) * 0.4,
        np.std(delta, axis=0) * 0.4,
        np.array([
            float(np.mean(centroid)) / nyq,
            float(np.std(centroid)) / nyq,
            float(np.mean(bandwidth)) / nyq,
            float(np.std(bandwidth)) / nyq,
            float(np.mean(rolloff)) / nyq,
            float(np.std(rolloff)) / nyq,
            float(np.mean(zcr)),
            float(np.std(zcr)),
            f0_mean,
            f0_std,
        ], dtype=np.float64),
    ])

    norm = float(np.linalg.norm(feats))
    if norm <= 1e-10:
        return None, {"reason": "zero_norm"}
    embedding = (feats / norm).astype(np.float32)

    # Best-effort anti-replay / recording heuristics
    hf_mask = freqs >= 5500.0
    total_e = float(np.sum(pow_spec)) + 1e-12
    hf_ratio = float(np.sum(pow_spec[:, hf_mask])) / total_e if np.any(hf_mask) else 0.0

    db = 10.0 * np.log10(v_energies)
    dynamic_range_db = float(np.percentile(db, 95) - np.percentile(db, 10))

    geom = np.exp(np.mean(np.log(np.maximum(pow_spec, 1e-12)), axis=1))
    arith = np.mean(pow_spec, axis=1) + 1e-12
    flatness = float(np.mean(geom / arith))

    replay_risk = 0.0
    flags = []
    # Small phone/laptop speakers heavily roll off >5.5 kHz
    if hf_ratio < 0.0025 and sample_rate >= 16000:
        replay_risk += 0.35
        flags.append("high_freq_rolloff")
    # Heavily compressed playback often exhibits very flat dynamic range
    if dynamic_range_db < 6.0:
        replay_risk += 0.30
        flags.append("compressed_dynamics")
    # Unusually high spectral flatness hints at speaker noise / re-recording
    if flatness > 0.38:
        replay_risk += 0.25
        flags.append("high_spectral_flatness")
    # Clipped playback detection
    clip_ratio = float(np.mean(np.abs(sig) >= 0.985))
    if clip_ratio > 0.03:
        replay_risk += 0.25
        flags.append("clipping")

    replay_risk = min(1.0, replay_risk)
    metrics = {
        "voiced_frames": int(np.sum(voiced_mask)),
        "peak_rms": round(peak_rms, 4),
        "hf_ratio": round(hf_ratio, 5),
        "dynamic_range_db": round(dynamic_range_db, 2),
        "spectral_flatness": round(flatness, 4),
        "replay_risk": round(replay_risk, 3),
        "replay_flags": flags,
    }
    return embedding, metrics


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-10 or nb <= 1e-10:
        return 0.0
    return float(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))


class VoiceVerifier:
    """Speaker verification & best-effort replay heuristics (local only)."""

    def __init__(self) -> None:
        self._recent_hashes: deque[str] = deque(maxlen=25)

    def enroll(self, samples: list[np.ndarray], sample_rate: int = 16000) -> tuple[Optional[dict], str]:
        embeddings = []
        for s in samples:
            emb, metrics = extract_voice_embedding(s, sample_rate=sample_rate)
            if emb is not None:
                embeddings.append(emb)
        if not embeddings:
            return None, "Could not detect clear speech in the voice samples. Please speak clearly and try again."
        mat = np.stack(embeddings, axis=0)
        centroid = np.mean(mat, axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm <= 1e-10:
            return None, "Voice enrollment failed due to invalid audio energy."
        centroid = centroid / norm
        return {
            "embedding": [round(float(x), 6) for x in centroid],
            "sample_count": len(embeddings),
            "sample_rate": int(sample_rate),
            "enrolled_at": int(time.time()),
        }, "ok"

    def verify(
        self,
        audio: np.ndarray,
        enrolled: Optional[dict],
        sensitivity: str = "medium",
        sample_rate: int = 16000,
    ) -> AuthResult:
        if not enrolled or not enrolled.get("embedding"):
            return AuthResult(False, "error", "Owner voice is not enrolled.", method="voice")

        # Reject exact replayed audio buffers (in addition to acoustic replay_risk).
        try:
            pcm_bytes = np.asarray(audio).tobytes()
            buf_hash = hashlib.sha256(pcm_bytes).hexdigest()[:24]
            if buf_hash in self._recent_hashes:
                return AuthResult(
                    False, "replay_suspected",
                    "Duplicate audio buffer detected (possible replay). Please speak live or use your PIN.",
                    confidence=0.0, replay_risk=1.0, method="voice",
                )
            self._recent_hashes.append(buf_hash)
        except Exception:
            pass

        emb, metrics = extract_voice_embedding(audio, sample_rate=sample_rate)
        if emb is None:
            return AuthResult(
                False, "no_speech",
                "No clear speech detected for voice verification. Please try again.",
                method="voice", details=metrics,
            )

        target = np.asarray(enrolled["embedding"], dtype=np.float32)
        if target.shape != emb.shape:
            return AuthResult(
                False, "error",
                "Stored voiceprint format mismatch. Please re-register your owner voice.",
                method="voice",
            )

        sim = _cosine_similarity(emb, target)
        # Map cosine similarity nicely into [0, 1] confidence for UI display
        confidence = float(np.clip(sim, 0.0, 1.0))
        replay_risk = float(metrics.get("replay_risk", 0.0))

        voice_thr, _ = SENSITIVITY_THRESHOLDS.get(sensitivity, SENSITIVITY_THRESHOLDS["medium"])

        # Reject suspicious playback/replay attempts (high sensitivity is stricter)
        replay_limit = {"low": 0.85, "medium": 0.70, "high": 0.55}.get(sensitivity, 0.70)
        if replay_risk >= replay_limit:
            return AuthResult(
                False, "replay_suspected",
                "Suspicious audio playback detected. Please re-authenticate with your PIN or live voice.",
                confidence=confidence, replay_risk=replay_risk,
                method="voice", details=metrics,
            )

        if sim >= voice_thr:
            return AuthResult(
                True, "ok",
                "Owner voice verified.",
                confidence=confidence, replay_risk=replay_risk,
                method="voice", details=metrics,
            )

        if sim >= (voice_thr - REAUTH_MARGIN):
            return AuthResult(
                False, "reauth",
                "Low voice confidence. Please re-authenticate with your PIN or speak again.",
                confidence=confidence, replay_risk=replay_risk,
                method="voice", details=metrics,
            )

        return AuthResult(
            False, "denied",
            DENIED_RESPONSE,
            confidence=confidence, replay_risk=replay_risk,
            method="voice", details=metrics,
        )


# ── Local Webcam Face Descriptor & Verification (OpenCV) ─────────────────────

def _get_face_cascade():
    if not HAVE_CV2:
        return None
    xml_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    if not xml_path.exists():
        return None
    return cv2.CascadeClassifier(str(xml_path))


def _compute_lbp_grid(gray: np.ndarray, grid: int = 4) -> np.ndarray:
    """Compute a normalized multi-region Local Binary Pattern histogram."""
    h, w = gray.shape
    padded = np.pad(gray, 1, mode="edge")
    center = padded[1:-1, 1:-1]
    lbp = np.zeros((h, w), dtype=np.uint8)
    offsets = [
        (-1, -1, 1), (-1, 0, 2), (-1, 1, 4), (0, 1, 8),
        (1, 1, 16), (1, 0, 32), (1, -1, 64), (0, -1, 128),
    ]
    for dy, dx, bit in offsets:
        neighbor = padded[1 + dy:1 + dy + h, 1 + dx:1 + dx + w]
        lbp |= ((neighbor >= center).astype(np.uint8) * bit)

    cell_h, cell_w = h // grid, w // grid
    hists = []
    for r in range(grid):
        for c in range(grid):
            patch = lbp[r * cell_h:(r + 1) * cell_h, c * cell_w:(c + 1) * cell_w]
            hist, _ = np.histogram(patch.ravel(), bins=16, range=(0, 256))
            hist = hist.astype(np.float32)
            s = float(np.sum(hist))
            if s > 0:
                hist /= s
            hists.append(hist)
    return np.concatenate(hists)


def extract_face_descriptor(
    frame_bgr: np.ndarray,
    cascade=None,
) -> tuple[Optional[np.ndarray], Optional[tuple[int, int, int, int]]]:
    """Detect the primary face in a BGR frame and return a normalized descriptor.
    Raw frames are never stored or transmitted."""
    if not HAVE_CV2 or frame_bgr is None or frame_bgr.size == 0:
        return None, None

    if frame_bgr.ndim == 3:
        gray_full = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    else:
        gray_full = frame_bgr.copy()

    det = cascade if cascade is not None else _get_face_cascade()
    if det is None:
        return None, None

    faces = det.detectMultiScale(
        gray_full, scaleFactor=1.15, minNeighbors=5, minSize=(70, 70)
    )
    if len(faces) == 0:
        return None, None

    # Largest detected face
    x, y, w, h = max(faces, key=lambda b: int(b[2]) * int(b[3]))
    crop = gray_full[y:y + h, x:x + w]
    crop = cv2.resize(crop, (128, 128), interpolation=cv2.INTER_AREA)

    # Lighting normalization (CLAHE) + elliptical mask to ignore background
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    norm_crop = clahe.apply(crop)
    mask = np.zeros((128, 128), dtype=np.uint8)
    cv2.ellipse(mask, (64, 64), (50, 60), 0, 0, 360, 255, -1)
    masked = cv2.bitwise_and(norm_crop, norm_crop, mask=mask)

    lbp_feat = _compute_lbp_grid(masked, grid=4)

    # Compact gradient orientation histogram (shape cue)
    gx = cv2.Sobel(masked.astype(np.float32), cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(masked.astype(np.float32), cv2.CV_32F, 0, 1, ksize=3)
    mag, ang = cv2.cartToPolar(gx, gy, angleInDegrees=True)
    ang_hist, _ = np.histogram(ang.ravel(), bins=16, range=(0, 360), weights=mag.ravel())
    ang_hist = ang_hist.astype(np.float32)
    if float(np.sum(ang_hist)) > 0:
        ang_hist /= float(np.sum(ang_hist))

    # Coarse normalized luminance grid (16x16)
    coarse = cv2.resize(masked, (16, 16), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
    coarse = (coarse - float(np.mean(coarse))) / (float(np.std(coarse)) + 1e-6)
    coarse *= 0.05

    feat = np.concatenate([lbp_feat, ang_hist * 0.8, coarse])
    n = float(np.linalg.norm(feat))
    if n <= 1e-10:
        return None, None
    return (feat / n).astype(np.float32), (int(x), int(y), int(w), int(h))


class FaceVerifier:
    """Local webcam face verification. Never records or saves footage."""

    def __init__(self):
        self._cascade = None

    def _ensure_cascade(self):
        if self._cascade is None:
            self._cascade = _get_face_cascade()
        return self._cascade

    @staticmethod
    def capture_frames_webcam(count: int = 5, camera_index: int = 0) -> list[np.ndarray]:
        """Grab a few frames into RAM only and immediately close the webcam."""
        if not HAVE_CV2:
            return []
        cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW if sys.platform == "win32" else 0)
        if not cap.isOpened():
            cap = cv2.VideoCapture(camera_index)
        if not cap.isOpened():
            return []
        frames: list[np.ndarray] = []
        try:
            # Brief warm-up reads discarded immediately
            for _ in range(4):
                cap.read()
            for _ in range(max(1, count)):
                ok, frame = cap.read()
                if ok and frame is not None:
                    frames.append(frame)
                time.sleep(0.08)
        finally:
            cap.release()
        return frames

    def enroll(self, frames_bgr: list[np.ndarray]) -> tuple[Optional[dict], str]:
        if not HAVE_CV2:
            return None, "OpenCV (cv2) is not available for face recognition."
        det = self._ensure_cascade()
        descriptors = []
        for frame in frames_bgr:
            desc, _ = extract_face_descriptor(frame, cascade=det)
            if desc is not None:
                descriptors.append(desc)
        if not descriptors:
            return None, "No face detected. Ensure good lighting and look directly at the camera."
        mat = np.stack(descriptors, axis=0)
        centroid = np.mean(mat, axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm <= 1e-10:
            return None, "Face enrollment failed due to invalid image descriptor."
        centroid /= norm
        return {
            "descriptor": [round(float(x), 6) for x in centroid],
            "sample_count": len(descriptors),
            "enrolled_at": int(time.time()),
        }, "ok"

    def verify(
        self,
        frame_bgr: np.ndarray,
        enrolled: Optional[dict],
        sensitivity: str = "medium",
    ) -> AuthResult:
        if not HAVE_CV2:
            return AuthResult(False, "error", "OpenCV (cv2) is not available.", method="face")
        if not enrolled or not enrolled.get("descriptor"):
            return AuthResult(False, "error", "Owner face is not enrolled.", method="face")

        desc, box = extract_face_descriptor(frame_bgr, cascade=self._ensure_cascade())
        if desc is None:
            return AuthResult(
                False, "no_face",
                "No face detected in camera frame.",
                method="face",
            )

        target = np.asarray(enrolled["descriptor"], dtype=np.float32)
        if target.shape != desc.shape:
            return AuthResult(
                False, "error",
                "Stored face template format mismatch. Please re-register your owner face.",
                method="face",
            )

        sim = _cosine_similarity(desc, target)
        confidence = float(np.clip(sim, 0.0, 1.0))
        _, face_thr = SENSITIVITY_THRESHOLDS.get(sensitivity, SENSITIVITY_THRESHOLDS["medium"])

        if sim >= face_thr:
            return AuthResult(
                True, "ok", "Owner face verified.",
                confidence=confidence, method="face", details={"box": box},
            )
        if sim >= (face_thr - REAUTH_MARGIN):
            return AuthResult(
                False, "reauth",
                "Low face confidence. Please look clearly at the camera or unlock with your PIN.",
                confidence=confidence, method="face", details={"box": box},
            )
        return AuthResult(
            False, "denied", DENIED_RESPONSE,
            confidence=confidence, method="face", details={"box": box},
        )


# ── Windows Workstation Lock Detection ───────────────────────────────────────

def is_windows_workstation_locked() -> bool:
    """Best-effort check whether the Windows desktop is currently locked."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
        if hdesk == 0:
            return True
        user32.CloseDesktop(hdesk)
        return False
    except Exception:
        return False


# ── Owner Security Manager ───────────────────────────────────────────────────

class OwnerSecurityManager:
    """Coordinates owner PIN/recovery, local voice & face auth, lock state,
    auto-lock monitoring, failed-attempt lockout, and audit events."""

    def __init__(self, config_dir: Optional[Path] = None):
        self.vault = EncryptedOwnerVault(config_dir=config_dir)
        self.voice_verifier = VoiceVerifier()
        self.face_verifier = FaceVerifier()

        self._lock = threading.RLock()
        self._data: dict = self.vault.load()
        self._authenticated: bool = not self._is_configured_unlocked()
        self._last_activity: float = time.monotonic()
        self._failed_attempts: int = 0
        self._lockout_until: float = 0.0
        self._lock_reason: str = ""
        self._audit_log: deque[dict] = deque(maxlen=100)
        self._last_auth_method: str = ""

        # Optional UI callbacks (bound by main.py)
        self._on_lock_cb: Optional[Callable[[str], None]] = None
        self._on_unlock_cb: Optional[Callable[[], None]] = None
        self._on_unauth_cb: Optional[Callable[[str], None]] = None
        self._on_status_cb: Optional[Callable[[str], None]] = None

        # Auto-lock monitor thread
        self._monitor_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None

        # If owner security is configured on boot, start LOCKED by default
        # so MIKEY never exposes privileged functions before owner verifies.
        if self.is_configured():
            self._authenticated = False
            self._lock_reason = "Owner authentication required on startup."

    def bind_callbacks(
        self,
        on_lock: Optional[Callable[[str], None]] = None,
        on_unlock: Optional[Callable[[], None]] = None,
        on_unauthorized: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        with self._lock:
            self._on_lock_cb = on_lock
            self._on_unlock_cb = on_unlock
            self._on_unauth_cb = on_unauthorized
            self._on_status_cb = on_status
        self._emit_status()

    # ── Settings helpers (lazy import config_manager to avoid import loops) ──

    @staticmethod
    def _cfg_voice_enabled() -> bool:
        try:
            from memory.config_manager import get_owner_voice_auth_enabled
            return get_owner_voice_auth_enabled()
        except Exception:
            return False

    @staticmethod
    def _cfg_face_enabled() -> bool:
        try:
            from memory.config_manager import get_owner_face_auth_enabled
            return get_owner_face_auth_enabled()
        except Exception:
            return False

    @staticmethod
    def _cfg_auto_lock_enabled() -> bool:
        try:
            from memory.config_manager import get_owner_auto_lock_enabled
            return get_owner_auto_lock_enabled()
        except Exception:
            return True

    @staticmethod
    def _cfg_auto_lock_minutes() -> int:
        try:
            from memory.config_manager import get_owner_auto_lock_minutes
            return get_owner_auto_lock_minutes()
        except Exception:
            return 5

    @staticmethod
    def _cfg_sensitivity() -> str:
        try:
            from memory.config_manager import get_owner_auth_sensitivity
            return get_owner_auth_sensitivity()
        except Exception:
            return "medium"

    # ── State queries ────────────────────────────────────────────────────────

    def _is_configured_unlocked(self) -> bool:
        return bool(self._data.get("pin_hash"))

    def is_configured(self) -> bool:
        with self._lock:
            return bool(self._data.get("pin_hash"))

    def has_voice_enrolled(self) -> bool:
        with self._lock:
            return bool(self._data.get("voice") and self._data["voice"].get("embedding"))

    def has_face_enrolled(self) -> bool:
        with self._lock:
            return bool(self._data.get("face") and self._data["face"].get("descriptor"))

    def is_voice_auth_active(self) -> bool:
        return self.is_configured() and self._cfg_voice_enabled() and self.has_voice_enrolled()

    def is_face_auth_active(self) -> bool:
        return self.is_configured() and self._cfg_face_enabled() and self.has_face_enrolled()

    def is_locked(self) -> bool:
        with self._lock:
            return self.is_configured() and not self._authenticated

    def lockout_remaining(self) -> float:
        with self._lock:
            return max(0.0, self._lockout_until - time.monotonic())

    def status_label(self) -> str:
        with self._lock:
            if not self.is_configured():
                return "OFF"
            if not self._authenticated:
                return "LOCKED"
            return "OWNER"

    def get_status(self) -> dict:
        with self._lock:
            return {
                "configured": self.is_configured(),
                "locked": self.is_locked(),
                "status_label": self.status_label(),
                "lock_reason": self._lock_reason,
                "voice_enrolled": self.has_voice_enrolled(),
                "face_enrolled": self.has_face_enrolled(),
                "voice_auth_enabled": self._cfg_voice_enabled(),
                "face_auth_enabled": self._cfg_face_enabled(),
                "auto_lock_enabled": self._cfg_auto_lock_enabled(),
                "auto_lock_minutes": self._cfg_auto_lock_minutes(),
                "sensitivity": self._cfg_sensitivity(),
                "failed_attempts": self._failed_attempts,
                "lockout_remaining_s": round(self.lockout_remaining(), 1),
                "last_auth_method": self._last_auth_method,
            }

    def get_audit_log(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return list(self._audit_log)[-limit:]

    def _audit(self, event: str, detail: str = "") -> None:
        self._audit_log.append({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "event": event,
            "detail": detail,
        })

    def _emit_status(self) -> None:
        cb = self._on_status_cb
        if cb:
            try:
                cb(self.status_label())
            except Exception:
                pass

    def _emit_unauthorized(self, detail: str) -> None:
        self._audit("UNAUTHORIZED", detail)
        cb = self._on_unauth_cb
        if cb:
            try:
                cb(detail)
            except Exception:
                pass

    def touch_activity(self) -> None:
        with self._lock:
            self._last_activity = time.monotonic()

    # ── Lock / Unlock / Failed Attempts ──────────────────────────────────────

    def lock(self, reason: str = "Locked by owner.") -> None:
        with self._lock:
            if not self.is_configured():
                return
            self._authenticated = False
            self._lock_reason = reason
            self._audit("LOCK", reason)
            cb = self._on_lock_cb
        self._emit_status()
        if cb:
            try:
                cb(reason)
            except Exception:
                pass

    def _grant_access(self, method: str) -> None:
        self._authenticated = True
        self._failed_attempts = 0
        self._lockout_until = 0.0
        self._lock_reason = ""
        self._last_auth_method = method
        self._last_activity = time.monotonic()
        self._audit("UNLOCK", method)
        cb = self._on_unlock_cb
        self._emit_status()
        if cb:
            try:
                cb()
            except Exception:
                pass

    def _record_failure(self, method: str, reason: str) -> None:
        self._failed_attempts += 1
        self._audit("AUTH_FAIL", f"{method}: {reason} (#{self._failed_attempts})")
        if self._failed_attempts >= MAX_FAILED_ATTEMPTS:
            mult = 2 ** max(0, self._failed_attempts - MAX_FAILED_ATTEMPTS)
            cooldown = min(MAX_LOCKOUT_SECONDS, BASE_LOCKOUT_SECONDS * mult)
            self._lockout_until = time.monotonic() + cooldown
            self._authenticated = False
            self._lock_reason = f"Too many failed attempts. Locked for {int(cooldown)}s."
            self._emit_status()
            cb = self._on_lock_cb
            if cb:
                try:
                    cb(self._lock_reason)
                except Exception:
                    pass

    # ── Owner PIN & Recovery Key ─────────────────────────────────────────────

    def setup_owner_pin(self, new_pin: str, current_pin: str = "") -> tuple[AuthResult, str]:
        """Set or change the owner PIN/passphrase. Returns (result, recovery_key).
        The recovery key is returned ONCE — store it safely."""
        pin = (new_pin or "").strip()
        if len(pin) < 4:
            return AuthResult(False, "error", "Owner PIN/passphrase must be at least 4 characters."), ""

        with self._lock:
            if self.is_configured():
                if not _verify_secret(current_pin, self._data.get("pin_hash")):
                    self._record_failure("pin_change", "wrong current PIN")
                    return AuthResult(False, "denied", "Current owner PIN is incorrect."), ""

            recovery_key = _generate_recovery_key()
            self._data["pin_hash"] = _hash_secret(pin)
            self._data["recovery_hash"] = _hash_secret(recovery_key.upper())
            self._data["updated_at"] = int(time.time())
            self.vault.save(self._data)
            self._grant_access("pin_setup")
            return AuthResult(True, "ok", "Owner PIN configured securely."), recovery_key

    def verify_pin(self, pin: str) -> AuthResult:
        with self._lock:
            if not self.is_configured():
                return AuthResult(True, "ok", "Owner security is not configured.", method="none")
            rem = self.lockout_remaining()
            if rem > 0:
                return AuthResult(
                    False, "locked",
                    f"Access temporarily locked. Try again in {int(rem) + 1}s.",
                    method="pin",
                )
            if _verify_secret((pin or "").strip(), self._data.get("pin_hash")):
                self._grant_access("pin")
                return AuthResult(True, "ok", "Owner authenticated.", confidence=1.0, method="pin")

            self._record_failure("pin", "incorrect PIN")
            self._emit_unauthorized("Incorrect owner PIN entered.")
            return AuthResult(False, "denied", DENIED_RESPONSE, method="pin")

    def verify_recovery_key(self, recovery_key: str, new_pin: str) -> tuple[AuthResult, str]:
        """Recover owner access with the one-time recovery key and rotate both
        PIN and recovery key."""
        rk = (recovery_key or "").strip().upper()
        pin = (new_pin or "").strip()
        if len(pin) < 4:
            return AuthResult(False, "error", "New PIN/passphrase must be at least 4 characters."), ""

        with self._lock:
            if not self.is_configured():
                return AuthResult(False, "error", "Owner security is not configured."), ""
            if _verify_secret(rk, self._data.get("recovery_hash")):
                next_rk = _generate_recovery_key()
                self._data["pin_hash"] = _hash_secret(pin)
                self._data["recovery_hash"] = _hash_secret(next_rk.upper())
                self._data["recovered_at"] = int(time.time())
                self.vault.save(self._data)
                self._grant_access("recovery_key")
                return AuthResult(True, "ok", "Owner access recovered and PIN rotated."), next_rk

            self._record_failure("recovery", "invalid recovery key")
            self._emit_unauthorized("Invalid recovery key attempt.")
            return AuthResult(False, "denied", "Invalid recovery key."), ""

    def reset_auth(self, credential: str, is_recovery: bool = False) -> AuthResult:
        """Reset all owner authentication data after verifying PIN or recovery key."""
        with self._lock:
            if not self.is_configured():
                return AuthResult(True, "ok", "Owner authentication is already reset.")
            key_field = "recovery_hash" if is_recovery else "pin_hash"
            val = (credential or "").strip()
            if is_recovery:
                val = val.upper()
            if not _verify_secret(val, self._data.get(key_field)):
                self._record_failure("reset", "invalid credential")
                return AuthResult(False, "denied", "Invalid owner credential. Reset denied.")

            self.vault.clear()
            self._data = {}
            self._authenticated = True
            self._failed_attempts = 0
            self._lockout_until = 0.0
            self._lock_reason = ""
            self._audit("RESET", "owner authentication reset")
            self._emit_status()
            return AuthResult(True, "ok", "Owner authentication has been reset.")

    # ── Biometric Enrollment (Owner Only) ────────────────────────────────────

    def enroll_voice(self, samples: list[np.ndarray], sample_rate: int = 16000) -> AuthResult:
        with self._lock:
            if self.is_configured() and not self._authenticated:
                return AuthResult(False, "denied", "Unlock with owner PIN before updating owner voice.")
            profile, msg = self.voice_verifier.enroll(samples, sample_rate=sample_rate)
            if profile is None:
                return AuthResult(False, "error", msg, method="voice")
            self._data["voice"] = profile
            self.vault.save(self._data)
            self._audit("ENROLL_VOICE", f"samples={profile['sample_count']}")
            return AuthResult(
                True, "ok",
                f"Owner voiceprint registered securely ({profile['sample_count']} samples).",
                method="voice",
            )

    def enroll_face(self, frames_bgr: list[np.ndarray]) -> AuthResult:
        with self._lock:
            if self.is_configured() and not self._authenticated:
                return AuthResult(False, "denied", "Unlock with owner PIN before updating owner face.")
            profile, msg = self.face_verifier.enroll(frames_bgr)
            if profile is None:
                return AuthResult(False, "error", msg, method="face")
            self._data["face"] = profile
            self.vault.save(self._data)
            self._audit("ENROLL_FACE", f"samples={profile['sample_count']}")
            return AuthResult(
                True, "ok",
                f"Owner face template registered securely ({profile['sample_count']} frames). No images saved.",
                method="face",
            )

    # ── Biometric Verification ───────────────────────────────────────────────

    def verify_voice_sample(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000,
        unlock_on_match: bool = True,
    ) -> AuthResult:
        with self._lock:
            if not self.is_configured() or not self._cfg_voice_enabled():
                return AuthResult(True, "ok", "Voice auth disabled.", method="voice")
            rem = self.lockout_remaining()
            if rem > 0:
                return AuthResult(
                    False, "locked",
                    f"Access temporarily locked. Try again in {int(rem) + 1}s.",
                    method="voice",
                )
            enrolled = self._data.get("voice")
            sens = self._cfg_sensitivity()

        res = self.voice_verifier.verify(audio, enrolled, sensitivity=sens, sample_rate=sample_rate)

        with self._lock:
            if res.ok:
                if unlock_on_match:
                    self._grant_access("voice")
                else:
                    self.touch_activity()
            elif res.status in ("denied", "replay_suspected"):
                self._record_failure("voice", f"{res.status} conf={res.confidence:.2f}")
                self._emit_unauthorized(f"Voice rejected ({res.status}, confidence {res.confidence:.0%}).")
            elif res.status == "reauth":
                self._audit("VOICE_REAUTH", f"low confidence={res.confidence:.2f}")
        return res

    def verify_face_frame(
        self,
        frame_bgr: np.ndarray,
        unlock_on_match: bool = True,
    ) -> AuthResult:
        with self._lock:
            if not self.is_configured() or not self._cfg_face_enabled():
                return AuthResult(True, "ok", "Face auth disabled.", method="face")
            rem = self.lockout_remaining()
            if rem > 0:
                return AuthResult(
                    False, "locked",
                    f"Access temporarily locked. Try again in {int(rem) + 1}s.",
                    method="face",
                )
            enrolled = self._data.get("face")
            sens = self._cfg_sensitivity()

        res = self.face_verifier.verify(frame_bgr, enrolled, sensitivity=sens)

        with self._lock:
            if res.ok:
                if unlock_on_match:
                    self._grant_access("face")
                else:
                    self.touch_activity()
            elif res.status == "denied":
                self._record_failure("face", f"conf={res.confidence:.2f}")
                self._emit_unauthorized(f"Unauthorized face detected (confidence {res.confidence:.0%}).")
            elif res.status == "reauth":
                self._audit("FACE_REAUTH", f"low confidence={res.confidence:.2f}")
        return res

    # ── Runtime Command & Tool Gates ─────────────────────────────────────────

    def authorize_command(self, source: str = "voice") -> AuthResult:
        """Check whether an incoming voice/text/remote command may proceed."""
        with self._lock:
            if not self.is_configured():
                return AuthResult(True, "ok", "Security not configured.", method="none")
            if self._authenticated:
                self.touch_activity()
                return AuthResult(True, "ok", "Owner session active.", method=self._last_auth_method)
            self._emit_unauthorized(f"Blocked {source} command while locked.")
            return AuthResult(False, "denied", DENIED_RESPONSE, method=source)

    def authorize_tool(self, tool_name: str, args: Optional[dict] = None) -> AuthResult:
        """Gate privileged laptop control / file / project tools."""
        with self._lock:
            if not self.is_configured():
                return AuthResult(True, "ok", "Security not configured.", method="none")
            if self._authenticated:
                self.touch_activity()
                return AuthResult(True, "ok", "Owner authorized.", method=self._last_auth_method)

            tag = "privileged" if tool_name in PRIVILEGED_TOOLS else "tool"
            self._emit_unauthorized(f"Blocked {tag} tool '{tool_name}' while locked.")
            return AuthResult(False, "denied", DENIED_RESPONSE, method=tag)

    # ── Auto-Lock Monitor ────────────────────────────────────────────────────

    def check_auto_lock(self) -> Optional[str]:
        """Check workstation lock and idle timeout. Returns lock reason if locked."""
        if not self.is_configured() or not self._cfg_auto_lock_enabled():
            return None
        if self.is_locked():
            return None
        if is_windows_workstation_locked():
            self.lock("Auto-locked: Windows workstation was locked.")
            return "workstation_locked"
        idle_mins = self._cfg_auto_lock_minutes()
        if idle_mins > 0:
            elapsed = time.monotonic() - self._last_activity
            if elapsed >= idle_mins * 60.0:
                self.lock(f"Auto-locked after {idle_mins} min of inactivity.")
                return "idle_timeout"
        return None

    def start_auto_lock_monitor(self, interval_seconds: float = 5.0) -> None:
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()

        def _loop():
            while not self._monitor_stop.wait(interval_seconds):
                try:
                    self.check_auto_lock()
                except Exception:
                    pass

        self._monitor_thread = threading.Thread(
            target=_loop, daemon=True, name="owner-autolock"
        )
        self._monitor_thread.start()

    def stop_auto_lock_monitor(self) -> None:
        self._monitor_stop.set()
