"""
Tests for WhisperEngine.

Patches WhisperModel and ModelManager internals to avoid GPU/model-file
dependencies. Verifies:
  - TranscriptionResult shape and field values
  - Lazy generator materialisation inside the thread
  - is_loaded() delegates to ModelManager.model
  - warmup() triggers get_model()
  - unload() triggers unload_model()
"""

from unittest.mock import MagicMock, patch

import pytest

from engine.base_engine import SegmentResult, TranscriptionResult
from engine.whisper_engine import WhisperEngine


@pytest.fixture
def mock_whisper_model():
    """Patch WhisperModel so no GPU is needed."""
    with (
        patch("engine.model_manager.WhisperModel") as MockClass,
    ):
        instance = MagicMock()
        MockClass.return_value = instance
        yield MockClass, instance


def _make_segment(start, end, text):
    seg = MagicMock()
    seg.start = start
    seg.end = end
    seg.text = text
    return seg


def _make_info(language="en"):
    info = MagicMock()
    info.language = language
    return info


def _build_engine(mock_whisper_model):
    """Construct a WhisperEngine with CPU/int8 for unit tests."""
    return WhisperEngine(
        model_name="tiny.en",
        device="cpu",
        compute_type="int8",
    )


class TestTranscribeReturnShape:
    def test_returns_transcription_result(self, mock_whisper_model):
        _, instance = mock_whisper_model
        segments = [
            _make_segment(0.0, 1.0, " Hello"),
            _make_segment(1.0, 2.0, " world"),
        ]
        instance.transcribe.return_value = (iter(segments), _make_info())

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        assert isinstance(result, TranscriptionResult)

    def test_text_joins_stripped_segments(self, mock_whisper_model):
        _, instance = mock_whisper_model
        segments = [
            _make_segment(0.0, 1.0, " Hello"),
            _make_segment(1.0, 2.0, " world"),
        ]
        instance.transcribe.return_value = (iter(segments), _make_info())

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        assert result.text == "Hello world"

    def test_segments_list_matches_input(self, mock_whisper_model):
        _, instance = mock_whisper_model
        raw = [_make_segment(0.0, 0.5, " Hi"), _make_segment(0.5, 1.2, " there")]
        instance.transcribe.return_value = (iter(raw), _make_info())

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        assert len(result.segments) == 2
        assert result.segments[0] == SegmentResult(start=0.0, end=0.5, text="Hi")
        assert result.segments[1] == SegmentResult(start=0.5, end=1.2, text="there")

    def test_language_comes_from_info(self, mock_whisper_model):
        _, instance = mock_whisper_model
        instance.transcribe.return_value = (iter([]), _make_info(language="fr"))

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        assert result.language == "fr"

    def test_processing_time_is_positive(self, mock_whisper_model):
        _, instance = mock_whisper_model
        instance.transcribe.return_value = (iter([]), _make_info())

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        assert result.processing_time >= 0.0

    def test_empty_audio_returns_empty_text(self, mock_whisper_model):
        _, instance = mock_whisper_model
        instance.transcribe.return_value = (iter([]), _make_info())

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        assert result.text == ""
        assert result.segments == []


class TestGeneratorMaterialisation:
    def test_lazy_generator_is_consumed(self, mock_whisper_model):
        """Verify list() is called on the generator (not returned raw)."""
        _, instance = mock_whisper_model
        consumed = []

        def tracking_gen():
            for seg in [_make_segment(0, 1, " test")]:
                consumed.append(seg)
                yield seg

        instance.transcribe.return_value = (tracking_gen(), _make_info())

        engine = _build_engine(mock_whisper_model)
        result = engine.transcribe("/fake/audio.wav")

        # Generator must be fully consumed by transcribe()
        assert len(consumed) == 1
        assert isinstance(result, TranscriptionResult)


class TestLifecycleDelegation:
    def test_is_loaded_true_when_model_set(self, mock_whisper_model):
        engine = _build_engine(mock_whisper_model)
        assert engine.is_loaded() is True  # ModelManager loads on __init__

    def test_is_loaded_false_after_unload(self, mock_whisper_model):
        engine = _build_engine(mock_whisper_model)
        engine.unload()
        assert engine.is_loaded() is False

    def test_warmup_calls_get_model(self, mock_whisper_model):
        engine = _build_engine(mock_whisper_model)
        with patch.object(engine._model_manager, "get_model") as mock_get:
            engine.warmup()
        mock_get.assert_called_once()

    def test_unload_calls_unload_model(self, mock_whisper_model):
        engine = _build_engine(mock_whisper_model)
        with patch.object(engine._model_manager, "unload_model") as mock_unload:
            engine.unload()
        mock_unload.assert_called_once()


def _spoken_pcm(seconds: float, seed: int = 7) -> bytes:
    """Loud bursts and pauses, so the planner can cut at silences."""
    import random

    rng = random.Random(seed)
    out = bytearray()
    while len(out) < 32000 * seconds:
        out += rng.randint(2000, 9000).to_bytes(2, "little", signed=True) * rng.randint(
            8000, 40000
        )
        out += b"\x00\x00" * rng.randint(6000, 12000)
    return bytes(out[: int(32000 * seconds)])


class _EchoModel:
    """Stands in for WhisperModel: one segment per call, named after the call,
    recording the audio length and prompt it was given."""

    def __init__(self):
        self.calls: list[tuple[float, str | None]] = []

    def transcribe(self, audio, initial_prompt=None, **_):
        seconds = len(audio) / 16000
        self.calls.append((seconds, initial_prompt))
        text = f" part{len(self.calls)}"
        return iter([_make_segment(0.5, seconds - 0.5, text)]), _make_info()


class TestWhisperStream:
    def test_short_dictation_is_one_decode_without_a_prompt(self, mock_whisper_model):
        engine = _build_engine(mock_whisper_model)
        model = _EchoModel()
        engine._model_manager.model = model

        result = engine.open_stream().finish(_spoken_pcm(9) + b"\x01")

        assert model.calls == [(9.0, None)]
        assert result.text == "part1"
        assert result.segments == [SegmentResult(start=0.5, end=8.5, text="part1")]

    def test_an_abandoned_stream_stops_before_its_next_window(self, mock_whisper_model):
        engine = _build_engine(mock_whisper_model)
        stream = engine.open_stream()

        class _LeavingModel(_EchoModel):
            def transcribe(self, audio, initial_prompt=None, **kwargs):
                stream.abandon()  # the client leaves during the first window
                return super().transcribe(audio, initial_prompt, **kwargs)

        model = _LeavingModel()
        engine._model_manager.model = model

        stream.commit(_spoken_pcm(100))  # several 28 s windows are ready

        assert len(model.calls) == 1

    def test_long_dictation_is_decoded_while_recording_with_chained_prompts(
        self, mock_whisper_model
    ):
        engine = _build_engine(mock_whisper_model)
        model = _EchoModel()
        engine._model_manager.model = model
        pcm = _spoken_pcm(100)
        stream = engine.open_stream()

        for end in range(6400, len(pcm), 6400):  # 200 ms frames, like the apps
            if stream.has_ready_work(end):
                stream.commit(pcm[:end])
        decoded_before_release = len(model.calls)
        result = stream.finish(pcm)

        assert decoded_before_release >= 3, "windows must decode while recording"
        assert all(seconds <= 28.0 for seconds, _ in model.calls)
        assert sum(seconds for seconds, _ in model.calls) == pytest.approx(100.0)
        prompts = [prompt for _, prompt in model.calls]
        assert prompts[0] is None
        assert prompts[1] == "part1" and prompts[2] == "part1 part2"
        assert result.text == " ".join(
            f"part{i}" for i in range(1, len(model.calls) + 1)
        )
        starts = [segment.start for segment in result.segments]
        assert starts == sorted(starts) and starts[-1] > 72, (
            "times are on the recording"
        )
