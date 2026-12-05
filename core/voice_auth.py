"""Slighty V0.1.7 — Local acoustic speaker verification & voice enrollment engine.

Trains a personal voiceprint from 3-5 short spoken samples using MFCCs,
delta dynamics, spectral slope/centroid, and autocorrelation F0 pitch statistics.
When Voice Lock is enabled, Slighty verifies the speaker locally before
forwarding speech to the LLM or waking up.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

if getattr(sys, "frozen", False):
    _BASE_DIR = Path(sys.executable).parent
else:
    _BASE_DIR = Path(__file__).resolve().parent.parent

VOICE_PROFILE_PATH = _BASE_DIR / "config" / "voice_profile.npz"
VOICE_META_PATH = _BASE_DIR / "config" / "voice_profile.json"

TARGET_SR = 16000
MIN_SPEECH_SECONDS = 0.35

SENSITIVITY_THRESHOLDS = {
    "relaxed": 0.74,
    "balanced": 0.81,
    "strict": 0.87,
}

TRAINING_PHRASES = [
    "Hey Slighty, check my schedule and open the workspace.",
    "Run a parallel search for the best hardware under budget.",
    "Create a new Python project and test it in the background.",
    "Only respond to my voice when Voice Lock is active.",
]


@dataclass
class VerificationResult:
    allowed: bool
    score: float
    threshold: float
    reason: str
    speech_seconds: float = 0.0


def _hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (10.0 ** (np.asarray(mel, dtype=np.float64) / 2595.0) - 1.0)


def _build_mel_filterbank(n_fft: int, sr: int, n_mels: int = 40,
                          fmin: float = 80.0, fmax: float = 7600.0) -> np.ndarray:
    fmax = min(fmax, sr * 0.49)
    mels = np.linspace(_hz_to_mel(fmin), _hz_to_mel(fmax), n_mels + 2)
    hz = _mel_to_hz(mels)
    bins = np.floor((n_fft + 1) * hz / sr).astype(int)
    n_freqs = n_fft // 2 + 1
    fb = np.zeros((n_mels, n_freqs), dtype=np.float64)
    for m in range(1, n_mels + 1):
        left, center, right = bins[m - 1], bins[m], bins[m + 1]
        if center <= left:
            center = left + 1
        if right <= center:
            right = center + 1
        for k in range(max(0, left), min(n_freqs, center)):
            fb[m - 1, k] = (k - left) / max(1, center - left)
        for k in range(max(0, center), min(n_freqs, right)):
            fb[m - 1, k] = (right - k) / max(1, right - center)
    return fb


_MEL_FB_CACHE: dict[tuple[int, int, int], np.ndarray] = {}


def _get_mel_fb(n_fft: int = 512, sr: int = TARGET_SR, n_mels: int = 40) -> np.ndarray:
    key = (n_fft, sr, n_mels)
    fb = _MEL_FB_CACHE.get(key)
    if fb is None:
        fb = _build_mel_filterbank(n_fft, sr, n_mels)
        _MEL_FB_CACHE[key] = fb
    return fb


def _to_float32(pcm: bytes | np.ndarray, sample_rate: int = TARGET_SR) -> np.ndarray:
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    else:
        arr = np.asarray(pcm)
        if arr.ndim > 1:
            arr = arr[:, 0]
        if arr.dtype == np.int16:
            arr = arr.astype(np.float32) / 32768.0
        else:
            arr = arr.astype(np.float32)
    if arr.size == 0:
        return arr
    if sample_rate != TARGET_SR and sample_rate > 0:
        new_len = max(1, int(round(arr.size * TARGET_SR / float(sample_rate))))
        x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)
    return arr


def _frame_signal(samples: np.ndarray, win_len: int = 400, hop_len: int = 160) -> np.ndarray:
    if samples.size < win_len:
        pad = np.zeros(win_len - samples.size, dtype=np.float32)
        samples = np.concatenate([samples, pad])
    n_frames = 1 + (samples.size - win_len) // hop_len
    idx = np.arange(win_len)[None, :] + hop_len * np.arange(n_frames)[:, None]
    return samples[idx]


def _estimate_f0_frames(raw_frames: np.ndarray, sr: int = TARGET_SR) -> tuple[np.ndarray, float]:
    """Autocorrelation pitch estimation over 65-380 Hz on voiced frames."""
    min_lag = max(1, int(sr / 380.0))
    max_lag = min(raw_frames.shape[1] - 2, int(sr / 65.0))
    if max_lag <= min_lag:
        return np.array([], dtype=np.float64), 0.0

    pitches: list[float] = []
    voiced_count = 0
    for fr in raw_frames:
        fr0 = fr - np.mean(fr)
        energy = float(np.dot(fr0, fr0))
        if energy <= 1e-8:
            continue
        ac = np.correlate(fr0, fr0, mode="full")[fr0.size - 1:]
        ac_norm = ac / (energy + 1e-12)
        seg = ac_norm[min_lag:max_lag + 1]
        if seg.size == 0:
            continue
        best_i = int(np.argmax(seg))
        peak = float(seg[best_i])
        if peak >= 0.42:
            voiced_count += 1
            lag = min_lag + best_i
            pitches.append(sr / float(lag))
    voiced_ratio = voiced_count / max(1, len(raw_frames))
    return np.asarray(pitches, dtype=np.float64), voiced_ratio


def extract_embedding(pcm: bytes | np.ndarray, sample_rate: int = TARGET_SR) -> tuple[Optional[np.ndarray], float]:
    """Compute an L2-normalized speaker voiceprint vector and active speech duration (s)."""
    samples = _to_float32(pcm, sample_rate)
    if samples.size < int(TARGET_SR * 0.25):
        return None, 0.0

    samples = samples - float(np.mean(samples))
    peak = float(np.max(np.abs(samples)))
    if peak < 0.005:
        return None, 0.0

    # Raw frames (for VAD + F0 pitch)
    raw_frames = _frame_signal(samples, 400, 160)
    frame_rms = np.sqrt(np.mean(raw_frames * raw_frames, axis=1))
    noise_floor = float(np.percentile(frame_rms, 10))
    # Only scale by noise_floor when quiet frames are actually present; an already
    # speech-gated buffer has high 10th-percentile energy.
    floor_term = (noise_floor * 2.0) if noise_floor < 0.025 else 0.025
    vad_thresh = max(0.006, floor_term, peak * 0.08)
    active_mask = frame_rms >= vad_thresh
    active_count = int(np.sum(active_mask))
    speech_seconds = active_count * 0.010
    if active_count < 24:
        return None, speech_seconds

    # Pre-emphasis for spectral/MFCC analysis
    emph = np.empty_like(samples)
    emph[0] = samples[0]
    emph[1:] = samples[1:] - 0.97 * samples[:-1]
    emph_frames = _frame_signal(emph, 400, 160)[active_mask]
    win = np.hamming(400).astype(np.float32)
    windowed = emph_frames * win[None, :]

    spec = np.abs(np.fft.rfft(windowed, n=512, axis=1))
    pow_spec = (spec * spec) / 512.0

    mel_fb = _get_mel_fb(512, TARGET_SR, 40)
    mel_energies = np.maximum(pow_spec @ mel_fb.T, 1e-10)
    log_mel = np.log(mel_energies)

    # DCT-II -> 20 MFCCs (skipping c0 loudness)
    n_mels = log_mel.shape[1]
    n_ceps = 20
    k = np.arange(1, n_ceps + 1)[:, None]
    n = np.arange(n_mels)[None, :]
    dct_mat = np.cos(np.pi * k * (2 * n + 1) / (2.0 * n_mels)) * np.sqrt(2.0 / n_mels)
    mfcc = log_mel @ dct_mat.T  # shape: (T, 20)

    # First & second order temporal derivatives
    if mfcc.shape[0] >= 5:
        delta = np.gradient(mfcc, axis=0)
        ddelta = np.gradient(delta, axis=0)
    else:
        delta = np.zeros_like(mfcc)
        ddelta = np.zeros_like(mfcc)

    # Spectral centroid, rolloff, and glottal slope
    freqs = np.fft.rfftfreq(512, 1.0 / TARGET_SR)
    spec_sum = np.sum(spec, axis=1) + 1e-9
    centroid = np.sum(spec * freqs[None, :], axis=1) / spec_sum / 4000.0
    cum_pow = np.cumsum(pow_spec, axis=1)
    total_pow = cum_pow[:, -1:] + 1e-12
    rolloff_idx = np.argmax(cum_pow >= 0.85 * total_pow, axis=1)
    rolloff = freqs[rolloff_idx] / 4000.0

    # Spectral slope across log-mel bands (normalized)
    mel_idx = np.linspace(-1.0, 1.0, n_mels)
    mel_centered = log_mel - np.mean(log_mel, axis=1, keepdims=True)
    slope = (mel_centered @ mel_idx) / (np.sum(mel_idx * mel_idx) + 1e-9)

    # Pitch features on active frames
    pitches, voiced_ratio = _estimate_f0_frames(raw_frames[active_mask], TARGET_SR)
    if pitches.size >= 5:
        log_f0 = np.log2(np.clip(pitches, 50.0, 500.0) / 100.0)
        f0_feats = np.array([
            float(np.median(log_f0)),
            float(np.percentile(log_f0, 75) - np.percentile(log_f0, 25)),
            float(np.std(log_f0)),
            voiced_ratio,
        ], dtype=np.float64)
    else:
        f0_feats = np.array([0.0, 0.0, 0.0, voiced_ratio], dtype=np.float64)

    # Combine static timbre + dynamic variability + pitch + spectral shape
    # Weight static MFCC mean higher because vocal tract geometry is primary.
    mfcc_mean = np.mean(mfcc, axis=0) * 1.4
    mfcc_std = np.std(mfcc, axis=0) * 0.7
    delta_std = np.std(delta, axis=0) * 0.55
    ddelta_std = np.std(ddelta, axis=0) * 0.35
    shape_feats = np.array([
        float(np.mean(centroid)), float(np.std(centroid)),
        float(np.mean(rolloff)), float(np.std(rolloff)),
        float(np.mean(slope)), float(np.std(slope)),
    ], dtype=np.float64) * 1.2
    f0_weighted = f0_feats * 2.2

    vec = np.concatenate([mfcc_mean, mfcc_std, delta_std, ddelta_std, shape_feats, f0_weighted])
    norm = float(np.linalg.norm(vec))
    if norm < 1e-9 or not np.all(np.isfinite(vec)):
        return None, speech_seconds
    return (vec / norm).astype(np.float32), speech_seconds


class VoiceAuthenticator:
    """Thread-safe speaker enrollment & verification manager."""

    def __init__(self, profile_path: Path = VOICE_PROFILE_PATH, meta_path: Path = VOICE_META_PATH):
        self.profile_path = Path(profile_path)
        self.meta_path = Path(meta_path)
        self._lock = threading.RLock()
        self._centroid: Optional[np.ndarray] = None
        self._samples: Optional[np.ndarray] = None
        self._meta: dict = {}
        self.reload()

    def reload(self) -> bool:
        with self._lock:
            self._centroid = None
            self._samples = None
            self._meta = {}
            if self.meta_path.exists():
                try:
                    self._meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
                except Exception:
                    self._meta = {}
            if self.profile_path.exists():
                try:
                    data = np.load(self.profile_path, allow_pickle=False)
                    c = np.asarray(data["centroid"], dtype=np.float32)
                    s = np.asarray(data["samples"], dtype=np.float32)
                    if c.ndim == 1 and s.ndim == 2 and c.size == s.shape[1]:
                        self._centroid = c / max(1e-9, float(np.linalg.norm(c)))
                        self._samples = s
                        return True
                except Exception:
                    pass
            return False

    def is_trained(self) -> bool:
        with self._lock:
            return self._centroid is not None and self._samples is not None and len(self._samples) > 0

    def status(self) -> dict:
        with self._lock:
            return {
                "trained": self.is_trained(),
                "sample_count": int(len(self._samples)) if self._samples is not None else 0,
                "created_at": self._meta.get("created_at", ""),
                "consistency": float(self._meta.get("consistency", 0.0)),
                "profile_path": str(self.profile_path),
            }

    def clear_profile(self) -> None:
        with self._lock:
            self._centroid = None
            self._samples = None
            self._meta = {}
            for p in (self.profile_path, self.meta_path):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass

    def enroll_pcm_samples(self, pcm_samples: list[bytes | np.ndarray],
                           sample_rate: int = TARGET_SR) -> tuple[bool, str, dict]:
        """Train and save the user's voiceprint from multiple spoken clips."""
        embeddings: list[np.ndarray] = []
        durations: list[float] = []
        for idx, clip in enumerate(pcm_samples):
            emb, dur = extract_embedding(clip, sample_rate)
            if emb is None:
                return False, f"Sample {idx + 1} had too little clear speech ({dur:.1f}s). Speak clearly and try again.", {}
            embeddings.append(emb)
            durations.append(dur)

        if len(embeddings) < 2:
            return False, "At least 2 voice samples are required for reliable training.", {}

        mat = np.vstack(embeddings).astype(np.float32)
        centroid = np.mean(mat, axis=0)
        centroid = centroid / max(1e-9, float(np.linalg.norm(centroid)))
        sims = mat @ centroid
        consistency = float(np.mean(sims))
        if consistency < 0.72:
            return (
                False,
                f"Samples were too inconsistent ({consistency:.0%}). Record in a quieter room with the same mic.",
                {"consistency": consistency},
            )

        meta = {
            "version": "0.1.8",
            "sample_count": int(mat.shape[0]),
            "dim": int(mat.shape[1]),
            "consistency": round(consistency, 4),
            "avg_speech_s": round(float(np.mean(durations)), 2),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

        with self._lock:
            self.profile_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_npz = self.profile_path.with_name(self.profile_path.stem + ".tmp.npz")
            np.savez(tmp_npz, centroid=centroid, samples=mat)
            os.replace(tmp_npz, self.profile_path)
            tmp_json = self.meta_path.with_name(self.meta_path.name + ".tmp")
            tmp_json.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            os.replace(tmp_json, self.meta_path)
            self._centroid = centroid
            self._samples = mat
            self._meta = meta

        return True, f"Voice profile trained ({len(embeddings)} samples, {consistency:.0%} consistency).", meta

    def verify(self, pcm: bytes | np.ndarray, sample_rate: int = TARGET_SR,
               sensitivity: str = "balanced") -> VerificationResult:
        """Verify whether `pcm` matches the enrolled owner's voice."""
        thresh = SENSITIVITY_THRESHOLDS.get((sensitivity or "balanced").lower(), 0.81)
        with self._lock:
            if not self.is_trained():
                return VerificationResult(True, 1.0, thresh, "no voice profile enrolled")
            centroid = self._centroid
            samples = self._samples

        emb, speech_s = extract_embedding(pcm, sample_rate)
        if emb is None:
            return VerificationResult(False, 0.0, thresh, "not enough speech", speech_s)

        cos_centroid = float(np.dot(emb, centroid))
        cos_best = float(np.max(samples @ emb))
        # Blend centroid stability with closest enrollment sample
        raw_score = 0.65 * cos_centroid + 0.35 * cos_best
        score = float(max(0.0, min(1.0, raw_score)))
        allowed = score >= thresh
        reason = "verified" if allowed else f"voice mismatch ({score:.0%} < {thresh:.0%})"
        return VerificationResult(allowed, score, thresh, reason, speech_s)


def record_clip(duration_s: float = 3.5, sample_rate: int = TARGET_SR,
                device=None, level_cb: Optional[Callable[[float], None]] = None,
                stop_event: Optional[threading.Event] = None) -> bytes:
    """Blocking microphone capture helper for UI enrollment & testing."""
    import sounddevice as sd

    chunks: list[np.ndarray] = []
    block = 512
    total_frames = int(duration_s * sample_rate)
    captured = 0
    done = threading.Event()

    def _cb(indata, frames, _t, _status):
        nonlocal captured
        arr = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
        chunks.append(arr)
        captured += len(arr)
        if level_cb is not None:
            try:
                rms = float(np.sqrt(np.mean((arr.astype(np.float32) / 32768.0) ** 2)))
                level_cb(min(1.0, rms * 8.0))
            except Exception:
                pass
        if captured >= total_frames or (stop_event is not None and stop_event.is_set()):
            done.set()

    with sd.InputStream(
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
        blocksize=block,
        device=device,
        callback=_cb,
    ):
        done.wait(timeout=duration_s + 1.5)

    if not chunks:
        return b""
    pcm = np.concatenate(chunks)[:total_frames]
    return pcm.astype(np.int16).tobytes()


class LiveVoiceGate:
    """Real-time utterance gate for continuous Gemini Live audio streaming.

    When enabled and trained, buffers speech until ~0.55s of active voice is
    collected, verifies the speaker off the audio callback thread, and either
    flushes + streams that utterance or discards it if an unauthorized speaker
    is talking.
    """

    def __init__(
        self,
        auth: VoiceAuthenticator,
        forward_fn: Callable[[bytes], None],
        on_decision: Optional[Callable[[bool, float], None]] = None,
        sensitivity_fn: Optional[Callable[[], str]] = None,
        sample_rate: int = TARGET_SR,
    ):
        self.auth = auth
        self.forward_fn = forward_fn
        self.on_decision = on_decision
        self.sensitivity_fn = sensitivity_fn or (lambda: "balanced")
        self.sample_rate = sample_rate

        self._lock = threading.Lock()
        self._state = "idle"  # idle | buffering | verifying | allow | reject
        self._buf: list[bytes] = []
        self._buf_bytes = 0
        self._speech_ms = 0.0
        self._quiet_ms = 0.0
        self._noise_floor = 0.006
        self._verify_q: queue.Queue = queue.Queue(maxsize=4)
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._verify_loop, daemon=True, name="slighty-voice-gate")
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._verify_q.put_nowait(None)
        except Exception:
            pass

    def reset(self) -> None:
        with self._lock:
            self._state = "idle"
            self._buf.clear()
            self._buf_bytes = 0
            self._speech_ms = 0.0
            self._quiet_ms = 0.0

    def feed(self, int16_chunk: bytes) -> None:
        if not int16_chunk:
            return
        arr = np.frombuffer(int16_chunk, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
        ms = (arr.size / float(self.sample_rate)) * 1000.0

        if rms < self._noise_floor:
            self._noise_floor = 0.9 * self._noise_floor + 0.1 * max(0.002, rms)
        else:
            self._noise_floor += (rms - self._noise_floor) * 0.002
        thresh = max(0.009, self._noise_floor * 3.0)
        is_speech = rms >= thresh

        to_forward: list[bytes] = []
        verify_payload: Optional[bytes] = None

        with self._lock:
            if self._state == "idle":
                # Keep small 250ms ring pre-roll
                self._buf.append(int16_chunk)
                self._buf_bytes += len(int16_chunk)
                max_pre = int(self.sample_rate * 0.25) * 2
                while self._buf_bytes > max_pre and len(self._buf) > 1:
                    self._buf_bytes -= len(self._buf.pop(0))
                if is_speech:
                    self._speech_ms += ms
                    if self._speech_ms >= 140.0:
                        self._state = "buffering"
                        self._quiet_ms = 0.0
                else:
                    self._speech_ms = 0.0

            elif self._state == "buffering":
                self._buf.append(int16_chunk)
                self._buf_bytes += len(int16_chunk)
                if is_speech:
                    self._speech_ms += ms
                    self._quiet_ms = 0.0
                    if self._speech_ms >= 650.0:
                        verify_payload = b"".join(self._buf)
                        self._state = "verifying"
                else:
                    self._quiet_ms += ms
                    if self._quiet_ms >= 750.0:
                        # Utterance ended early; verify what we have if enough speech
                        if self._speech_ms >= 350.0:
                            verify_payload = b"".join(self._buf)
                            self._state = "verifying"
                        else:
                            self._state = "idle"
                            self._buf.clear()
                            self._buf_bytes = 0
                            self._speech_ms = 0.0

            elif self._state == "verifying":
                self._buf.append(int16_chunk)
                self._buf_bytes += len(int16_chunk)
                if self._buf_bytes > self.sample_rate * 2 * 4:
                    # Safety cap while verifying
                    self._buf.pop(0)

            elif self._state == "allow":
                to_forward.append(int16_chunk)
                if is_speech:
                    self._quiet_ms = 0.0
                else:
                    self._quiet_ms += ms
                    if self._quiet_ms >= 950.0:
                        self._state = "idle"
                        self._buf.clear()
                        self._buf_bytes = 0
                        self._speech_ms = 0.0

            elif self._state == "reject":
                if is_speech:
                    self._quiet_ms = 0.0
                else:
                    self._quiet_ms += ms
                    if self._quiet_ms >= 850.0:
                        self._state = "idle"
                        self._buf.clear()
                        self._buf_bytes = 0
                        self._speech_ms = 0.0

        for chunk in to_forward:
            self.forward_fn(chunk)

        if verify_payload is not None:
            try:
                self._verify_q.put_nowait(verify_payload)
            except queue.Full:
                with self._lock:
                    self._state = "idle"
                    self._buf.clear()
                    self._buf_bytes = 0

    def _verify_loop(self) -> None:
        while not self._stop.is_set():
            payload = self._verify_q.get()
            if payload is None or self._stop.is_set():
                break
            try:
                sens = self.sensitivity_fn()
                res = self.auth.verify(payload, self.sample_rate, sens)
            except Exception:
                res = VerificationResult(True, 1.0, 0.8, "fallback")

            flush_chunks: list[bytes] = []
            with self._lock:
                if self._state == "verifying":
                    if res.allowed:
                        self._state = "allow"
                        self._quiet_ms = 0.0
                        flush_chunks = list(self._buf)
                        self._buf.clear()
                        self._buf_bytes = 0
                    else:
                        self._state = "reject"
                        self._quiet_ms = 0.0
                        self._buf.clear()
                        self._buf_bytes = 0

            if self.on_decision is not None:
                try:
                    self.on_decision(res.allowed, res.score)
                except Exception:
                    pass

            for chunk in flush_chunks:
                self.forward_fn(chunk)


_GLOBAL_AUTH: Optional[VoiceAuthenticator] = None
_AUTH_LOCK = threading.Lock()


def get_authenticator() -> VoiceAuthenticator:
    global _GLOBAL_AUTH
    with _AUTH_LOCK:
        if _GLOBAL_AUTH is None:
            _GLOBAL_AUTH = VoiceAuthenticator()
        return _GLOBAL_AUTH
