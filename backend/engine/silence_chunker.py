"""Dependency-free silence-aware chunk planning for 16-kHz PCM audio."""

from __future__ import annotations

import math
import sys
from array import array
from dataclasses import dataclass

PCM_SAMPLE_WIDTH_BYTES = 2
# 5 analysis frames of 20 ms: a cut without a qualifying pause goes to the
# quietest 0.1 s, long enough to be a gap between words, not a dip inside one.
_QUIET_STRETCH_FRAMES = 5


@dataclass(frozen=True, slots=True)
class ChunkWindow:
    """Audio sent to the model and the non-overlapping range it owns."""

    audio_start_sample: int
    audio_end_sample: int
    keep_start_sample: int
    keep_end_sample: int
    cut_at_silence: bool


def whole_samples(pcm: bytes) -> bytes:
    """pcm without a trailing half sample (a client may send an odd byte
    count; the WAV path drops it the same way)."""
    return pcm[: len(pcm) - len(pcm) % PCM_SAMPLE_WIDTH_BYTES]


def _decode_pcm16le(pcm: bytes) -> array[int]:
    if len(pcm) % PCM_SAMPLE_WIDTH_BYTES:
        raise ValueError("PCM input must contain complete 16-bit samples.")

    samples = array("h")
    samples.frombytes(pcm)
    if samples.itemsize != PCM_SAMPLE_WIDTH_BYTES:
        raise RuntimeError("This platform does not provide 16-bit signed short arrays.")
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _cut_candidates(
    samples: array[int],
    *,
    search_start: int,
    search_end: int,
    sample_rate: int,
    silence_threshold_dbfs: float,
    min_silence_seconds: float,
) -> tuple[int | None, int | None]:
    """The latest qualifying silence midpoint in the search range, and the
    centre of its quietest stretch (_QUIET_STRETCH_FRAMES frames).

    The quietest stretch is the cut when no silence qualifies (a noisy room,
    or speech with no 0.3 s pause): the gap between two words, rather than a
    fixed sample that may land in the middle of one.
    """

    analysis_frame_samples = max(1, round(sample_rate * 0.02))
    min_silence_samples = max(1, round(sample_rate * min_silence_seconds))
    silence_amplitude = round(32767 * math.pow(10.0, silence_threshold_dbfs / 20.0))
    silence_power_limit = silence_amplitude * silence_amplitude

    latest_midpoint: int | None = None
    silent_run_start: int | None = None
    silent_run_end = search_start
    # Per-frame mean power, kept for the quietest stretch.
    frame_starts: list[int] = []
    frame_powers: list[float] = []

    for frame_start in range(search_start, search_end, analysis_frame_samples):
        frame_end = min(frame_start + analysis_frame_samples, search_end)
        frame = samples[frame_start:frame_end]
        sum_squares = sum(sample * sample for sample in frame)
        is_silent = sum_squares <= silence_power_limit * len(frame)
        frame_starts.append(frame_start)
        frame_powers.append(sum_squares / len(frame))

        if is_silent:
            if silent_run_start is None:
                silent_run_start = frame_start
            silent_run_end = frame_end
            continue

        if (
            silent_run_start is not None
            and silent_run_end - silent_run_start >= min_silence_samples
        ):
            latest_midpoint = (silent_run_start + silent_run_end) // 2
        silent_run_start = None

    if (
        silent_run_start is not None
        and silent_run_end - silent_run_start >= min_silence_samples
    ):
        latest_midpoint = (silent_run_start + silent_run_end) // 2

    return latest_midpoint, _quietest_stretch_centre(
        frame_starts, frame_powers, analysis_frame_samples
    )


def _quietest_stretch_centre(
    frame_starts: list[int], frame_powers: list[float], frame_samples: int
) -> int | None:
    """Centre of the quietest run of _QUIET_STRETCH_FRAMES frames (the latest
    on a tie, so a window covers as much as it can), or None if too short."""
    span = _QUIET_STRETCH_FRAMES
    if len(frame_powers) < span:
        return None
    window_power = sum(frame_powers[:span])
    best_power, best_first = window_power, 0
    for first in range(1, len(frame_powers) - span + 1):
        window_power += frame_powers[first + span - 1] - frame_powers[first - 1]
        if window_power <= best_power:
            best_power, best_first = window_power, first
    return frame_starts[best_first] + (span * frame_samples) // 2


_DEFAULT_SILENCE_DBFS = -35.0
_DEFAULT_MIN_SILENCE_SECONDS = 0.3


def split_point(pcm: bytes, *, around: int, radius: int, sample_rate: int) -> int:
    """A sample near ``around`` (within ``radius``) to split pcm at: the latest
    pause there, else its quietest 0.1 s, else ``around`` itself."""
    samples = _decode_pcm16le(whole_samples(pcm))
    start = max(0, around - radius)
    end = min(len(samples), around + radius)
    silence, quietest = _cut_candidates(
        samples,
        search_start=start,
        search_end=end,
        sample_rate=sample_rate,
        silence_threshold_dbfs=_DEFAULT_SILENCE_DBFS,
        min_silence_seconds=_DEFAULT_MIN_SILENCE_SECONDS,
    )
    return silence or quietest or around


def voiced_seconds(pcm: bytes, *, sample_rate: int) -> float:
    """Seconds of pcm louder than the pause threshold (20 ms frames)."""
    samples = _decode_pcm16le(whole_samples(pcm))
    frame = max(1, round(sample_rate * 0.02))
    amplitude = round(32767 * math.pow(10.0, _DEFAULT_SILENCE_DBFS / 20.0))
    limit = amplitude * amplitude
    voiced = 0
    for start in range(0, len(samples), frame):
        chunk = samples[start : start + frame]
        if sum(sample * sample for sample in chunk) > limit * len(chunk):
            voiced += len(chunk)
    return voiced / sample_rate


@dataclass(frozen=True, slots=True)
class ChunkPolicy:
    """Validated chunking parameters, converted to samples."""

    sample_rate: int
    max_audio_samples: int
    overlap_samples: int
    logical_span: int
    minimum_progress: int
    min_silence_seconds: float
    silence_threshold_dbfs: float

    @classmethod
    def create(
        cls,
        *,
        sample_rate: int,
        max_audio_seconds: float,
        overlap_seconds: float = 0.8,
        silence_search_seconds: float = 6.0,
        min_silence_seconds: float = _DEFAULT_MIN_SILENCE_SECONDS,
        silence_threshold_dbfs: float = _DEFAULT_SILENCE_DBFS,
    ) -> ChunkPolicy:
        if sample_rate <= 0:
            raise ValueError("sample_rate must be greater than zero.")
        if max_audio_seconds <= 0:
            raise ValueError("max_audio_seconds must be greater than zero.")
        if overlap_seconds < 0:
            raise ValueError("overlap_seconds cannot be negative.")
        if silence_search_seconds <= 0:
            raise ValueError("silence_search_seconds must be greater than zero.")
        if min_silence_seconds <= 0:
            raise ValueError("min_silence_seconds must be greater than zero.")
        if silence_threshold_dbfs >= 0:
            raise ValueError("silence_threshold_dbfs must be negative.")

        max_audio_samples = max(1, round(sample_rate * max_audio_seconds))
        overlap_samples = round(sample_rate * overlap_seconds)
        if overlap_samples * 2 >= max_audio_samples:
            raise ValueError(
                "overlap_seconds must be less than half max_audio_seconds."
            )
        logical_span = max_audio_samples - (2 * overlap_samples)
        search_samples = min(
            round(sample_rate * silence_search_seconds), logical_span // 2
        )
        return cls(
            sample_rate=sample_rate,
            max_audio_samples=max_audio_samples,
            overlap_samples=overlap_samples,
            logical_span=logical_span,
            minimum_progress=max(1, logical_span - search_samples),
            min_silence_seconds=min_silence_seconds,
            silence_threshold_dbfs=silence_threshold_dbfs,
        )

    def final_after(self, keep_start: int) -> int:
        """Samples a recording needs, past which the window at keep_start can
        no longer be the last one: it is then fixed whatever audio follows."""
        return max(0, keep_start - self.overlap_samples) + self.max_audio_samples


def _window_at(
    samples: array[int], keep_start: int, total_samples: int, policy: ChunkPolicy
) -> ChunkWindow:
    """The window whose keep range starts at keep_start.

    A non-final window reads only samples before policy.final_after(keep_start),
    so it is the same however much audio comes after: this is what lets
    windows be committed while a recording is still arriving.
    """
    audio_start = max(0, keep_start - policy.overlap_samples)
    if total_samples - audio_start <= policy.max_audio_samples:
        return ChunkWindow(
            audio_start_sample=audio_start,
            audio_end_sample=total_samples,
            keep_start_sample=keep_start,
            keep_end_sample=total_samples,
            cut_at_silence=False,
        )

    ideal_boundary = keep_start + policy.logical_span
    silence_boundary, quietest = _cut_candidates(
        samples,
        search_start=keep_start + policy.minimum_progress,
        search_end=ideal_boundary,
        sample_rate=policy.sample_rate,
        silence_threshold_dbfs=policy.silence_threshold_dbfs,
        min_silence_seconds=policy.min_silence_seconds,
    )
    keep_end = silence_boundary or quietest or ideal_boundary
    return ChunkWindow(
        audio_start_sample=audio_start,
        audio_end_sample=min(total_samples, keep_end + policy.overlap_samples),
        keep_start_sample=keep_start,
        keep_end_sample=keep_end,
        cut_at_silence=silence_boundary is not None,
    )


def _plan_from(
    samples: array[int], keep_start: int, policy: ChunkPolicy
) -> tuple[ChunkWindow, ...]:
    """Every window from keep_start to the end of a finished recording."""
    total_samples = len(samples)
    if keep_start == 0 and total_samples <= policy.max_audio_samples:
        # One window, even for an empty recording.
        return (_window_at(samples, 0, total_samples, policy),)
    windows: list[ChunkWindow] = []
    while keep_start < total_samples:
        window = _window_at(samples, keep_start, total_samples, policy)
        windows.append(window)
        keep_start = window.keep_end_sample
    return tuple(windows)


def plan_silence_aware_chunks(
    pcm: bytes,
    *,
    sample_rate: int,
    max_audio_seconds: float,
    overlap_seconds: float = 0.8,
    silence_search_seconds: float = 6.0,
    min_silence_seconds: float = _DEFAULT_MIN_SILENCE_SECONDS,
    silence_threshold_dbfs: float = _DEFAULT_SILENCE_DBFS,
) -> tuple[ChunkWindow, ...]:
    """Plan bounded model requests with silence-preferred logical boundaries.

    Adjacent model requests overlap for acoustic context. ``keep_*`` ranges
    partition the original recording without overlap; word timestamps are used
    by the caller to retain each decoded word from exactly one partition.
    """
    policy = ChunkPolicy.create(
        sample_rate=sample_rate,
        max_audio_seconds=max_audio_seconds,
        overlap_seconds=overlap_seconds,
        silence_search_seconds=silence_search_seconds,
        min_silence_seconds=min_silence_seconds,
        silence_threshold_dbfs=silence_threshold_dbfs,
    )
    return _plan_from(_decode_pcm16le(pcm), 0, policy)


class IncrementalChunkPlanner:
    """The same plan as plan_silence_aware_chunks, released window by window
    while a recording is still arriving.

    ``ready`` hands out each window as soon as enough audio has arrived to fix
    it; ``finish`` plans the rest once the recording is complete. Together
    they yield exactly the windows the batch planner would, so transcribing
    early changes when the text arrives, never what it says.
    """

    def __init__(self, policy: ChunkPolicy):
        self._policy = policy
        self._keep_start = 0

    @property
    def needs_samples(self) -> int:
        """Recording length (samples) past which the next window is fixed."""
        return self._policy.final_after(self._keep_start)

    def ready(self, pcm: bytes) -> tuple[ChunkWindow, ...]:
        """Windows fixed by the audio so far (pcm: the recording up to now)."""
        if len(pcm) // PCM_SAMPLE_WIDTH_BYTES <= self.needs_samples:
            return ()
        samples = _decode_pcm16le(pcm)
        windows: list[ChunkWindow] = []
        while len(samples) > self.needs_samples:
            window = _window_at(samples, self._keep_start, len(samples), self._policy)
            windows.append(window)
            self._keep_start = window.keep_end_sample
        return tuple(windows)

    def finish(self, pcm: bytes) -> tuple[ChunkWindow, ...]:
        """The remaining windows of the complete recording."""
        windows = _plan_from(_decode_pcm16le(pcm), self._keep_start, self._policy)
        if windows:
            self._keep_start = windows[-1].keep_end_sample
        return windows
