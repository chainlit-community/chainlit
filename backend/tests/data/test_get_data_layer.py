import warnings
from unittest.mock import AsyncMock, Mock

import pytest

import chainlit.data
from chainlit.data import get_data_layer


async def test_get_data_layer(
    mock_data_layer: AsyncMock,
    mock_get_data_layer: Mock,
):
    # Check whether the data layer is properly set
    assert mock_data_layer == get_data_layer()

    mock_get_data_layer.assert_called_once()

    # Getting the data layer again, should not result in additional call
    assert mock_data_layer == get_data_layer()

    mock_get_data_layer.assert_called_once()


@pytest.fixture
def fresh_data_layer_state(monkeypatch: pytest.MonkeyPatch, test_config):
    monkeypatch.setattr(chainlit.data, "_data_layer", None)
    monkeypatch.setattr(chainlit.data, "_data_layer_initialized", False)
    monkeypatch.setattr(test_config.code, "data_layer", None)
    monkeypatch.setattr("chainlit.config.config", test_config)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("LITERAL_API_KEY", raising=False)


def test_get_data_layer_literal_api_key_only_warns(
    monkeypatch: pytest.MonkeyPatch, fresh_data_layer_state
):
    monkeypatch.setenv("LITERAL_API_KEY", "lit-key")

    with pytest.warns(UserWarning, match="LiteralAI data layer has been removed"):
        assert get_data_layer() is None


def test_get_data_layer_no_env_returns_none_without_warning(
    fresh_data_layer_state,
):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert get_data_layer() is None


def test_get_data_layer_literal_api_key_warns_only_once(
    monkeypatch: pytest.MonkeyPatch, fresh_data_layer_state
):
    monkeypatch.setenv("LITERAL_API_KEY", "lit-key")

    with pytest.warns(UserWarning, match="LiteralAI data layer has been removed"):
        assert get_data_layer() is None

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert get_data_layer() is None


def test_get_data_layer_custom_layer_wins_over_literal_api_key(
    monkeypatch: pytest.MonkeyPatch, fresh_data_layer_state, test_config
):
    monkeypatch.setenv("LITERAL_API_KEY", "lit-key")
    custom_data_layer = Mock()
    monkeypatch.setattr(test_config.code, "data_layer", lambda: custom_data_layer)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert get_data_layer() is custom_data_layer


_STORAGE_ENV_VARS = (
    "BUCKET_NAME",
    "APP_AWS_REGION",
    "APP_AWS_ACCESS_KEY",
    "APP_AWS_SECRET_KEY",
    "DEV_AWS_ENDPOINT",
    "APP_GCS_PROJECT_ID",
    "APP_GCS_CLIENT_EMAIL",
    "APP_GCS_PRIVATE_KEY",
    "APP_AZURE_STORAGE_ACCOUNT",
    "APP_AZURE_STORAGE_ACCESS_KEY",
)


@pytest.fixture
def postgres_env(monkeypatch: pytest.MonkeyPatch, fresh_data_layer_state):
    """Configure DATABASE_URL only: no storage client, no timeout override."""
    for name in _STORAGE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DATABASE_COMMAND_TIMEOUT", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    return monkeypatch


def test_get_data_layer_reads_command_timeout_from_env(postgres_env):
    from chainlit.data.chainlit_data_layer import ChainlitDataLayer

    postgres_env.setenv("DATABASE_COMMAND_TIMEOUT", "5")

    data_layer = get_data_layer()

    assert isinstance(data_layer, ChainlitDataLayer)
    assert data_layer.command_timeout == 5.0


def test_get_data_layer_command_timeout_defaults_to_60(postgres_env):
    from chainlit.data.chainlit_data_layer import ChainlitDataLayer

    data_layer = get_data_layer()

    assert isinstance(data_layer, ChainlitDataLayer)
    assert data_layer.command_timeout == 60.0


def test_get_data_layer_command_timeout_zero_disables_it(postgres_env):
    from chainlit.data.chainlit_data_layer import ChainlitDataLayer

    postgres_env.setenv("DATABASE_COMMAND_TIMEOUT", "0")

    data_layer = get_data_layer()

    assert isinstance(data_layer, ChainlitDataLayer)
    assert data_layer.command_timeout is None


def test_get_data_layer_invalid_command_timeout_raises(postgres_env):
    postgres_env.setenv("DATABASE_COMMAND_TIMEOUT", "abc")

    with pytest.raises(ValueError, match="DATABASE_COMMAND_TIMEOUT"):
        get_data_layer()


def test_get_data_layer_invalid_command_timeout_fails_before_storage_client(
    postgres_env,
):
    postgres_env.setenv("DATABASE_COMMAND_TIMEOUT", "abc")
    postgres_env.setenv("APP_AWS_REGION", "us-east-1")
    postgres_env.setenv("APP_AWS_ACCESS_KEY", "key")
    postgres_env.setenv("APP_AWS_SECRET_KEY", "secret")
    s3_client = Mock()
    postgres_env.setattr("chainlit.data.storage_clients.s3.S3StorageClient", s3_client)

    with pytest.raises(ValueError, match="DATABASE_COMMAND_TIMEOUT"):
        get_data_layer()

    s3_client.assert_not_called()
