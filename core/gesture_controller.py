"""
Privacy-friendly, opt-in webcam MediaPipe Hands gesture recognizer for MIKEY.

Design:
  • Zero startup cost & zero webcam access unless explicitly enabled by the user.
  • Automatically downloads & caches `hand_landmarker.task` on first activation.
  • Immediately releases the webcam when disabled or on shutdown.
"""
from __future__ import annotations

from collections import deque
from pathlib import Path
import threading
import time
import urllib.request
from typing import Callable

_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)


def _model_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "gesture_models" / "hand_landmarker.task"


def ensure_gesture_model(logger: Callable[[str], None] = print) -> Path:
    p = _model_path()
    if p.is_file() and p.stat().st_size > 100_000:
        return p
    p.parent.mkdir(parents=True, exist_ok=True)
    logger("Gestures: downloading MediaPipe HandLandmarker model (one-time)…")
    tmp = p.with_suffix(".tmp")
    urllib.request.urlretrieve(_MODEL_URL, str(tmp))
    tmp.replace(p)
    logger("Gestures: model ready.")
    return p


class HandGestureController:
    """Runs MediaPipe HandLandmarker on webcam frames in a background thread."""

    def __init__(
        self,
        on_gesture: Callable[[str, float], None],
        logger: Callable[[str], None] = print,
    ):
        self._on_gesture = on_gesture
        self._logger = logger
        self._running = False
        self._thread: threading.Thread | None = None
        self._wrist_x: deque[float] = deque(maxlen=12)
        self._last_gesture = "none"
        self._last_emit = 0.0

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> bool:
        if self._running:
            return True
        self._running = True
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="HandGestureThread"
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        self._wrist_x.clear()

    def _classify(self, lm) -> str:
        def ext(tip: int, pip: int) -> bool:
            return lm[tip].y < lm[pip].y - 0.025

        index_up = ext(8, 6)
        middle_up = ext(12, 10)
        ring_up = ext(16, 14)
        pinky_up = ext(20, 18)
        thumb_up = (lm[4].y < lm[3].y - 0.03) and (lm[4].y < lm[5].y)

        self._wrist_x.append(float(lm[0].x))
        wave_span = (
            max(self._wrist_x) - min(self._wrist_x)
            if len(self._wrist_x) >= 8
            else 0.0
        )

        if index_up and middle_up and ring_up and pinky_up:
            return "wave" if wave_span > 0.14 else "open_palm"
        if index_up and middle_up and not ring_up and not pinky_up:
            return "peace"
        if index_up and not middle_up and not ring_up and not pinky_up:
            return "pointing"
        if thumb_up and not index_up and not middle_up and not ring_up and not pinky_up:
            return "thumbs_up"
        if not index_up and not middle_up and not ring_up and not pinky_up:
            return "closed_fist"
        return "none"

    def _loop(self) -> None:
        cap = None
        landmarker = None
        try:
            import cv2
            import mediapipe as mp
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision

            model_file = ensure_gesture_model(self._logger)
            base_opts = mp_python.BaseOptions(model_asset_path=str(model_file))
            opts = vision.HandLandmarkerOptions(
                base_options=base_opts,
                running_mode=vision.RunningMode.VIDEO,
                num_hands=1,
            )
            landmarker = vision.HandLandmarker.create_from_options(opts)
            cap = cv2.VideoCapture(0)
            if not cap or not cap.isOpened():
                self._logger("Gestures: webcam unavailable.")
                self._running = False
                return
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 320)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 240)
            self._logger("Gestures: MediaPipe Hands active.")

            t0 = time.monotonic()
            while self._running:
                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.05)
                    continue
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                ts_ms = int((time.monotonic() - t0) * 1000)
                res = landmarker.detect_for_video(mp_img, ts_ms)
                if res.hand_landmarks:
                    lm = res.hand_landmarks[0]
                    if len(lm) == 21:
                        g = self._classify(lm)
                        now = time.monotonic()
                        if g != "none" and (
                            g != self._last_gesture or (now - self._last_emit) > 1.8
                        ):
                            self._last_gesture = g
                            self._last_emit = now
                            try:
                                self._on_gesture(g, 0.9)
                            except Exception:
                                pass
                time.sleep(0.03)
        except Exception as e:
            self._logger(f"Gestures: stopped — {e}")
        finally:
            self._running = False
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            if landmarker is not None:
                try:
                    landmarker.close()
                except Exception:
                    pass
