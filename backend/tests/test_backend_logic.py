"""
WhisperDoc Backend Logic Tests (PyTest)
---------------------------------------
Tests the core business logic of the backend without requiring a GPU.
- Mocks WhisperModel and Torch to allow running in lightweight environments.
- Verifies: ModelManager (loading/unloading), ConnectionManager (handshake/errors).

Usage:
  - cd backend
  - pytest tests/test_backend_logic.py
"""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# We rely on local patching in fixtures instead of global sys.modules hijacking.
from engine.model_manager import ModelManager
from protocol.websocket_handler import ConnectionManager


@pytest.fixture
def mock_whisper():
    """Mock the WhisperModel class to avoid loading real weights."""
    with patch("engine.model_manager.WhisperModel") as MockClass:
        mock_instance = MagicMock()
        MockClass.return_value = mock_instance
        yield MockClass


@pytest.mark.asyncio
async def test_model_manager_loading(mock_whisper):
    """Test that the model loads initially and sets correct state."""
    manager = ModelManager("test_model", "cpu", "int8")

    # Assert model was initialized
    mock_whisper.assert_called_once()
    assert manager.model is not None

    # get_model returns the resident instance without reloading
    assert manager.get_model() == manager.model
    mock_whisper.assert_called_once()


@pytest.mark.asyncio
async def test_model_manager_unload_logic(mock_whisper):
    """Test that the model unloads after timeout using Time Travel."""
    manager = ModelManager("test_model", "cpu", "int8")

    # 1. Initial State: Loaded
    assert manager.model is not None

    # 2. Travel forward in time (31 minutes)
    future_time = time.time() + 1861

    with patch("time.time", return_value=future_time):
        # Trigger the monitor check manually (simulating the loop)
        # The logic is: if (now - last_used > timeout) -> unload
        if manager.model and (time.time() - manager.last_used > 1800):
            manager.unload_model()

    # 3. Assert Unloaded
    assert manager.model is None

    # 4. Request Model Again -> Should Reload
    assert manager.get_model() is not None
    # Verify WhisperModel was called twice (initial + reload)
    assert mock_whisper.call_count == 2


@pytest.mark.asyncio
async def test_connection_manager_handshake():
    """Test that ConnectionManager sends the correct Hello packet."""
    # Setup: mock engine reports model as loaded
    mock_engine = MagicMock()
    mock_engine.is_loaded.return_value = True

    manager = ConnectionManager(mock_engine, app_version="1.0.0")
    mock_ws = AsyncMock()

    # Action: Client Connects
    await manager.connect(mock_ws)

    # Assert: Accept was called
    mock_ws.accept.assert_awaited_once()

    # Assert: Hello JSON was sent with expected fields
    call_args = mock_ws.send_json.call_args[0][0]
    assert call_args["event"] == "hello"
    assert call_args["status"] == "ready"
    assert "version" in call_args


@pytest.mark.asyncio
async def test_connection_manager_structured_error():
    """Test that no-audio scenarios return structured errors."""
    mock_engine = MagicMock()
    manager = ConnectionManager(mock_engine, app_version="1.0.0")
    mock_ws = AsyncMock()

    # Mock a connection that has NO buffer data
    manager.active_connections[mock_ws] = {"buffer": bytearray()}

    # Action: Trigger transcription
    await manager.transcribe_and_send(mock_ws)

    # Assert output is structured error
    call_args = mock_ws.send_json.call_args[0][0]
    assert call_args["event"] == "error"
    assert call_args["code"] == 422
    assert call_args["error_code"] == "NO_AUDIO"


@pytest.mark.asyncio
async def test_failed_transcription_consumes_audio_buffer():
    """A failed utterance must not be retained and appended to the next one."""
    mock_engine = MagicMock()
    mock_engine.transcribe.side_effect = ValueError("bounded chunk failure")
    manager = ConnectionManager(mock_engine, app_version="1.0.0")
    mock_ws = AsyncMock()
    original_buffer = bytearray(b"failed utterance")
    manager.active_connections[mock_ws] = {
        "buffer": original_buffer,
        "id": "1234",
        "user_id": "test-user",
        "incognito": False,
    }

    await manager.transcribe_and_send(mock_ws)

    assert manager.active_connections[mock_ws]["buffer"] == bytearray()
    assert manager.active_connections[mock_ws]["buffer"] is not original_buffer
    assert original_buffer == bytearray()
    call_args = mock_ws.send_json.call_args[0][0]
    assert call_args["error_code"] == "TRANSCRIPTION_FAILED"


@pytest.mark.parametrize(
    ("supported", "loaded_with"),
    [
        (
            {"float32", "int8", "int8_float32", "float16", "int8_float16"},
            "int8_float16",
        ),
        ({"float32", "int8", "int8_float32"}, "auto"),  # no float16, like a CPU
    ],
)
def test_gpu_without_the_requested_compute_type_falls_back_to_auto(
    mock_whisper, supported, loaded_with
):
    """A GPU that cannot run the configured type still loads the model,
    where CTranslate2 would refuse it with a ValueError."""
    with patch("engine.model_manager._supported_compute_types", lambda _: supported):
        ModelManager("test_model", "cuda", "int8_float16")

    assert mock_whisper.call_args.kwargs["compute_type"] == loaded_with
