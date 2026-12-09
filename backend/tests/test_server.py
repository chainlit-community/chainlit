import asyncio
import datetime
import logging
import os
import pathlib
import threading
from pathlib import Path
from typing import Callable
from unittest.mock import AsyncMock, Mock, create_autospec, mock_open

import httpx
import pytest
from fastapi.testclient import TestClient

from chainlit.auth import get_current_user
from chainlit.config import (
    APP_ROOT,
    ChainlitConfig,
    SpontaneousFileUploadFeature,
)
from chainlit.server import app
from chainlit.types import AskFileSpec
from chainlit.user import PersistedUser


@pytest.fixture
def test_client():
    return TestClient(app)


@pytest.fixture
def mock_load_translation(test_config: ChainlitConfig, monkeypatch: pytest.MonkeyPatch):
    mock_method = Mock(return_value={"key": "value"})
    monkeypatch.setattr("chainlit.config.ChainlitConfig.load_translation", mock_method)

    return mock_method


def test_project_translations_default_language(
    test_client: TestClient, mock_load_translation: Mock
):
    """Test with default language."""
    response = test_client.get("/project/translations")
    assert response.status_code == 200
    assert "translation" in response.json()
    mock_load_translation.assert_called_once_with("en-US")
    mock_load_translation.reset_mock()


def test_project_translations_specific_language(
    test_client: TestClient, mock_load_translation: Mock
):
    """Test with a specific language."""

    response = test_client.get("/project/translations?language=fr-FR")
    assert response.status_code == 200
    assert "translation" in response.json()
    mock_load_translation.assert_called_once_with("fr-FR")
    mock_load_translation.reset_mock()


def test_project_translations_invalid_language(
    test_client: TestClient, mock_load_translation: Mock
):
    """Test with an invalid language."""

    response = test_client.get("/project/translations?language=invalid")
    assert response.status_code == 422

    assert (
        "translation" not in response.json()
    )  # It should fall back to default translation
    assert not mock_load_translation.called


def test_project_translations_bcp47_language(
    test_client: TestClient, mock_load_translation: Mock
):
    """Regression test for https://github.com/Chainlit/chainlit/issues/1352."""

    response = test_client.get("/project/translations?language=es-419")
    assert response.status_code == 200
    assert "translation" in response.json()
    mock_load_translation.assert_called_once_with("es-419")
    mock_load_translation.reset_mock()


@pytest.fixture
def mock_get_current_user():
    """Override get_current_user() dependency."""

    # Programming sucks!
    # Ref: https://github.com/fastapi/fastapi/issues/3331#issuecomment-1182452859
    app.dependency_overrides[get_current_user] = create_autospec(lambda: None)

    yield app.dependency_overrides[get_current_user]

    del app.dependency_overrides[get_current_user]


async def test_project_settings(test_client: TestClient, mock_get_current_user: Mock):
    """Burn test for project settings."""
    response = test_client.get(
        "/project/settings",
    )

    mock_get_current_user.assert_called_once()

    assert response.status_code == 200, response.json()
    data = response.json()

    assert "ui" in data
    assert "features" in data
    assert "userEnv" in data
    assert "dataPersistence" in data
    assert "threadResumable" in data
    assert "markdown" in data
    assert "debugUrl" in data
    assert data["chatProfiles"] == []
    assert data["starters"] == []


def test_project_settings_path_traversal(
    test_client: TestClient,
    mock_get_current_user: Mock,
    tmp_path: Path,
    test_config: ChainlitConfig,
):
    """Test to prevent path traversal in project settings."""

    # Create a mock chainlit directory structure
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (tmp_path / "README.md").write_text("This is a secret README")

    # This is required for the exploit to occur.
    chainlit_dir = app_dir / "chainlit_stuff"
    chainlit_dir.mkdir()

    # Mock the config root
    test_config.root = str(app_dir)

    # Attempt to access the file using path traversal
    response = test_client.get(
        "/project/settings", params={"language": "stuff/../../README"}
    )

    # Should not be able to read the file
    assert "This is a secret README" not in response.text

    assert response.status_code == 422

    # The response should not contain the normally expected keys
    data = response.json()
    assert "ui" not in data
    assert "features" not in data
    assert "userEnv" not in data
    assert "dataPersistence" not in data
    assert "threadResumable" not in data
    assert "markdown" not in data
    assert "chatProfiles" not in data
    assert "starters" not in data
    assert "debugUrl" not in data


def test_get_avatar_default(test_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Test with default avatar."""
    response = test_client.get("/avatars/default")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")


def test_get_avatar_custom(test_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Test with custom avatar."""
    custom_avatar_path = os.path.join(
        APP_ROOT, "public", "avatars", "custom_avatar.png"
    )
    os.makedirs(os.path.dirname(custom_avatar_path), exist_ok=True)
    with open(custom_avatar_path, "wb") as f:
        f.write(b"fake image data")

    response = test_client.get("/avatars/custom_avatar")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")
    assert response.content == b"fake image data"

    # Clean up
    os.remove(custom_avatar_path)


def test_get_avatar_with_spaces(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test with custom avatar."""
    custom_avatar_path = os.path.join(APP_ROOT, "public", "avatars", "my_assistant.png")
    os.makedirs(os.path.dirname(custom_avatar_path), exist_ok=True)
    with open(custom_avatar_path, "wb") as f:
        f.write(b"fake image data")

    response = test_client.get("/avatars/My Assistant")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")
    assert response.content == b"fake image data"

    # Clean up
    os.remove(custom_avatar_path)


def test_get_avatar_non_existent_favicon(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test with non-existent avatar (should return favicon)."""
    favicon_response = test_client.get("/favicon")
    assert favicon_response.status_code == 200

    response = test_client.get("/avatars/non_existent")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")
    assert response.content == favicon_response.content


def test_avatar_path_traversal(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    """Test to prevent potential path traversal in avatar route on Windows."""

    # Create a Mock object for the glob function
    mock_glob = Mock(return_value=[])
    monkeypatch.setattr("chainlit.server.glob.glob", mock_glob)

    mock_open_inst = mock_open(read_data=b'{"should_not": "Be readable."}')
    monkeypatch.setattr("builtins.open", mock_open_inst)

    # Attempt to access a file using path traversal
    response = test_client.get("/avatars/..%5C..%5Capp")

    # No glob should ever be called
    assert not mock_glob.called

    # Should return an error status
    assert response.status_code == 400


@pytest.fixture
def mock_session_get_by_id_patched(mock_session: Mock, monkeypatch: pytest.MonkeyPatch):
    test_session_id = "test_session_id"

    # Mock the WebsocketSession.get_by_id method to return the mock session
    monkeypatch.setattr(
        "chainlit.session.WebsocketSession.get_by_id",
        lambda session_id: mock_session if session_id == test_session_id else None,
    )

    return mock_session


def test_get_file_success(
    test_client: TestClient,
    mock_session_get_by_id_patched: Mock,
    tmp_path: pathlib.Path,
    mock_get_current_user: Mock,
):
    """
    Test successful retrieval of a file from a session.
    """
    # Set current_user to match session.user
    mock_get_current_user.return_value = mock_session_get_by_id_patched.user

    # Create test data
    test_content = b"Test file content"
    test_file_id = "test_file_id"

    # Create a temporary file with the test content
    test_file = tmp_path / "test_file"
    test_file.write_bytes(test_content)

    mock_session_get_by_id_patched.files = {
        test_file_id: {
            "id": test_file_id,
            "path": test_file,
            "name": "test.txt",
            "type": "text/plain",
            "size": len(test_content),
        }
    }

    # Make the GET request to retrieve the file
    response = test_client.get(
        f"/project/file/{test_file_id}?session_id={mock_session_get_by_id_patched.id}"
    )

    # Verify the response
    assert response.status_code == 200
    assert response.content == test_content
    assert response.headers["content-type"].startswith("text/plain")


def test_get_file_not_existent_file(
    test_client: TestClient,
    mock_session_get_by_id_patched: Mock,
    mock_get_current_user: Mock,
):
    """
    Test retrieval of a non-existing file from a session.
    """
    # Set current_user to match session.user
    mock_get_current_user.return_value = mock_session_get_by_id_patched.user

    # Make the GET request to retrieve the file
    response = test_client.get("/project/file/test_file_id?session_id=test_session_id")

    # Verify the response
    assert response.status_code == 404


def test_get_file_non_existing_session(
    test_client: TestClient,
    tmp_path: pathlib.Path,
    mock_session_get_by_id_patched: Mock,
    mock_session: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Test that an unauthenticated user cannot retrieve a file uploaded by an authenticated user.
    """

    # Attempt to access the file without authentication by providing an invalid session_id
    response = test_client.get(
        "/project/file/nonexistent?session_id=unauthenticated_session_id"
    )

    # Verify the response
    assert response.status_code == 401  # Unauthorized


def test_upload_file_success(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
):
    """Test successful file upload."""

    # Prepare the files to upload
    file_content = b"Sample file content"
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    # Mock the persist_file method to return a known value
    expected_file_id = "mocked_file_id"
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={
            "id": expected_file_id,
            "name": "test_upload.txt",
            "type": "text/plain",
            "size": len(file_content),
        }
    )

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    # Verify the response
    assert response.status_code == 200
    response_data = response.json()
    assert "id" in response_data
    assert response_data["id"] == expected_file_id
    assert response_data["name"] == "test_upload.txt"
    assert response_data["type"] == "text/plain"
    assert response_data["size"] == len(file_content)

    # Verify that persist_file was called with the correct arguments
    mock_session_get_by_id_patched.persist_file.assert_called_once_with(
        name="test_upload.txt", content=file_content, mime="text/plain"
    )


def test_file_access_by_different_user(
    test_client: TestClient,
    mock_session_get_by_id_patched: Mock,
    persisted_test_user: PersistedUser,
    tmp_path: pathlib.Path,
    mock_session_factory: Callable[..., Mock],
):
    """Test that a file uploaded by one user cannot be accessed by another user."""

    # Prepare the files to upload
    file_content = b"Sample file content"
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    # Mock the persist_file method to return a known value
    expected_file_id = "mocked_file_id"
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={
            "id": expected_file_id,
            "name": "test_upload.txt",
            "type": "text/plain",
            "size": len(file_content),
        }
    )

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    # Verify the response
    assert response.status_code == 200

    response_data = response.json()
    assert "id" in response_data
    file_id = response_data["id"]

    # Create a second session with a different user
    second_session = mock_session_factory(
        id="another_session_id",
        user=PersistedUser(
            id="another_user_id",
            createdAt=datetime.datetime.now().isoformat(),
            identifier="another_user_identifier",
        ),
    )

    # Attempt to access the uploaded file using the second user's session
    response = test_client.get(
        f"/project/file/{file_id}?session_id={second_session.id}"
    )

    # Verify that the access attempt fails
    assert response.status_code == 401  # Unauthorized


class TestGetThreadElementThreadScope:
    """GET /project/thread/{thread_id}/element/{element_id} must only return
    elements of that thread, even when the data layer ignores the thread."""

    @pytest.fixture(autouse=True)
    def as_user(self, persisted_test_user: PersistedUser):
        app.dependency_overrides[get_current_user] = lambda: persisted_test_user
        yield
        del app.dependency_overrides[get_current_user]

    @pytest.fixture
    def data_layer(
        self, persisted_test_user: PersistedUser, monkeypatch: pytest.MonkeyPatch
    ) -> AsyncMock:
        data_layer = AsyncMock()
        data_layer.get_thread_author.return_value = persisted_test_user.identifier
        monkeypatch.setattr("chainlit.server.get_data_layer", lambda: data_layer)
        monkeypatch.setattr("chainlit.data.acl.get_data_layer", lambda: data_layer)
        return data_layer

    def test_element_of_other_thread_is_not_returned(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        data_layer.get_element.return_value = {
            "id": "element-id",
            "threadId": "other-thread",
        }

        response = test_client.get("/project/thread/own-thread/element/element-id")

        assert response.status_code == 404

    def test_element_of_own_thread_is_returned(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        element = {"id": "element-id", "threadId": "own-thread"}
        data_layer.get_element.return_value = element

        response = test_client.get("/project/thread/own-thread/element/element-id")

        assert response.status_code == 200
        assert response.json() == element

    def test_element_without_thread_id_key_is_returned(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        """Back-compat: a data layer whose `ElementDict` omits `threadId`
        (the TypedDict is `total=False`) must not be refused."""
        element = {"id": "element-id"}
        data_layer.get_element.return_value = element

        response = test_client.get("/project/thread/own-thread/element/element-id")

        assert response.status_code == 200
        assert response.json() == element


def test_upload_file_missing_file(
    test_client: TestClient,
    mock_session: Mock,
):
    """Test file upload with missing file in the request."""

    # Make the POST request without a file
    response = test_client.post(
        "/project/file",
        data={"session_id": mock_session.id},
    )

    # Verify the response
    assert response.status_code == 422  # Unprocessable Entity
    assert "detail" in response.json()


def test_upload_file_invalid_session(
    test_client: TestClient,
):
    """Test file upload with an invalid session."""

    # Prepare the files to upload
    file_content = b"Sample file content"
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    # Make the POST request with an invalid session_id
    response = test_client.post(
        "/project/file",
        files=files,
        data={"session_id": "invalid_session_id"},
    )

    # Verify the response
    assert response.status_code == 422


def test_upload_file_unauthorized(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
):
    """Test file upload without proper authorization."""

    # Mock the upload_file_session to have no user
    mock_session_get_by_id_patched.user = None

    # Prepare the files to upload
    file_content = b"Sample file content"
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        data={"session_id": mock_session_get_by_id_patched.id},
    )

    assert response.status_code == 422


def test_upload_file_disabled(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """Test file upload being disabled by config."""

    # Set accept in config
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=False),
    )

    # Prepare the files to upload
    file_content = b"Sample file content"
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    # Verify the response
    assert response.status_code == 400


@pytest.mark.parametrize(
    ("accept_pattern", "mime_type", "expected_status"),
    [
        ({"image/*": [".png", ".gif", ".jpeg", ".jpg"]}, "image/jpeg", 400),
        (["image/*"], "text/plain", 400),
        (["image/*", "application/*"], "text/plain", 400),
        (["image/png", "application/pdf"], "image/jpeg", 400),
        (["text/*"], "text/plain", 200),
        (["application/*"], "application/pdf", 200),
        (["image/*"], "image/jpeg", 200),
        (["image/*", "text/*"], "text/plain", 200),
        (["*/*"], "text/plain", 200),
        (["*/*"], "image/jpeg", 200),
        (["*/*"], "application/pdf", 200),
        (["image/*", "application/*"], "application/pdf", 200),
        (["image/*", "application/*"], "image/jpeg", 200),
        (["image/png", "application/pdf"], "image/png", 200),
        (["image/png", "application/pdf"], "application/pdf", 200),
        ({"image/*": []}, "image/jpeg", 200),
        (
            {"image/*": [".png", ".gif", ".jpeg", ".jpg"]},
            "text/plain",
            400,
        ),  # mime type not allowed
        (
            {"*/*": [".txt", ".gif", ".jpeg", ".jpg"]},
            "text/plain",
            200,
        ),  # extension allowed
        (
            {"*/*": [".gif", ".jpeg", ".jpg"]},
            "text/plain",
            400,
        ),  # extension not allowed
    ],
)
def test_upload_file_mime_type_check(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    accept_pattern: list[str],
    mime_type: str,
    expected_status: int,
):
    """Test check of mime_type."""

    # Set accept in config
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, accept=accept_pattern),
    )

    # Prepare the files to upload
    file_content = b"Sample file content"
    files = {
        "file": ("test_upload.txt", file_content, mime_type),
    }

    # Mock the persist_file method to return a known value
    expected_file_id = "mocked_file_id"
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={
            "id": expected_file_id,
            "name": "test_upload.txt",
            "type": "text/plain",
            "size": len(file_content),
        }
    )

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    # Verify the response
    assert response.status_code == expected_status


@pytest.mark.parametrize(
    ("file_content", "content_multiplier", "max_size_mb", "expected_status"),
    [
        (b"1", 1, 1, 200),
        (b"11", 1024 * 1024, 1, 400),
    ],
)
def test_upload_file_size_check(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    file_content: bytes,
    content_multiplier: int,
    max_size_mb: int,
    expected_status: int,
):
    """Test check of max_size_mb."""

    file_content = file_content * content_multiplier

    # Set accept in config
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(max_size_mb=max_size_mb, enabled=True),
    )

    # Prepare the files to upload
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    # Mock the persist_file method to return a known value
    expected_file_id = "mocked_file_id"
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={
            "id": expected_file_id,
            "name": "test_upload.txt",
            "type": "text/plain",
            "size": len(file_content),
        }
    )

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    # Verify the response
    assert response.status_code == expected_status


@pytest.mark.parametrize(
    (
        "file_content",
        "content_multiplier",
        "max_size_mb",
        "parent_id",
        "expected_status",
        "accept",
    ),
    [
        (b"1", 1, 1, "mocked_parent_id", 200, ["text/plain"]),
        (b"11", 1024 * 1024, 1, "mocked_parent_id", 400, ["text/plain"]),
        (b"11", 1, 1, "invalid_parent_id", 404, ["text/plain"]),
        (b"11", 1, 1, "mocked_parent_id", 400, ["image/gif"]),
    ],
)
def test_ask_file_with_spontaneous_upload_disabled(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    file_content: bytes,
    content_multiplier: int,
    max_size_mb: int,
    parent_id: str,
    expected_status: int,
    accept: list[str],
):
    """Test file upload being disabled by config."""

    # Set accept in config
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=False),
    )

    # Prepare the files to upload
    file_content = file_content * content_multiplier
    files = {
        "file": ("test_upload.txt", file_content, "text/plain"),
    }

    expected_file_id = "mocked_file_id"
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={
            "id": expected_file_id,
            "name": "test_upload.txt",
            "type": "text/plain",
            "size": len(file_content),
        }
    )

    mock_session_get_by_id_patched.files_spec = {
        "mocked_parent_id": AskFileSpec(
            step_id="mocked_file_spec",
            timeout=1,
            type="file",
            accept=accept,
            max_files=1,
            max_size_mb=max_size_mb,
        )
    }

    # Make the POST request to upload the file
    response = test_client.post(
        "/project/file",
        files=files,
        params={
            "session_id": mock_session_get_by_id_patched.id,
            "ask_parent_id": parent_id,
        },
    )

    # Verify the response
    assert response.status_code == expected_status


def _with_upload_feature(cfg: ChainlitConfig, **kwargs) -> ChainlitConfig:
    """A copy of cfg as a chat profile's config_overrides would produce."""
    from chainlit.config import ChainlitConfigOverrides, FeaturesSettings

    return cfg.with_overrides(
        ChainlitConfigOverrides(
            features=FeaturesSettings(
                spontaneous_file_upload=SpontaneousFileUploadFeature(**kwargs)
            )
        )
    )


@pytest.mark.parametrize(
    ("global_feature", "session_feature", "mime_type", "expected_status"),
    [
        # CVE-2026-110699: the profile disables uploads, the UI hides them
        (dict(enabled=True), dict(enabled=False), "text/plain", 400),
        # the profile enables what the global config disables
        (dict(enabled=False), dict(enabled=True), "text/plain", 200),
        # the profile's accept list applies
        (
            dict(enabled=True, accept=["*/*"]),
            dict(enabled=True, accept=["image/*"]),
            "text/html",
            400,
        ),
        (
            dict(enabled=True, accept=["*/*"]),
            dict(enabled=True, accept=["image/*"]),
            "image/png",
            200,
        ),
    ],
)
def test_upload_file_uses_session_config(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    global_feature: dict,
    session_feature: dict,
    mime_type: str,
    expected_status: int,
):
    """Uploads are validated against the session's config (with its chat
    profile's overrides), not the global config."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(**global_feature),
    )
    session_config = _with_upload_feature(test_config, **session_feature)
    mock_session_get_by_id_patched.get_config = Mock(return_value=session_config)
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": mime_type, "size": 1}
    )

    response = test_client.post(
        "/project/file",
        files={"file": ("f", b"x", mime_type)},
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    assert response.status_code == expected_status


def test_upload_file_size_uses_session_config(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_size_mb=500),
    )
    mock_session_get_by_id_patched.get_config = Mock(
        return_value=_with_upload_feature(test_config, enabled=True, max_size_mb=1)
    )

    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"1" * (1024 * 1024 + 1), "text/plain")},
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("max_files", "existing_files", "expected_status"),
    [
        (2, 1, 200),
        (2, 2, 400),
        (3, 2, 200),
        (3, 3, 400),
        (0, 0, 400),
    ],
)
def test_upload_file_max_files_check(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    max_files: int,
    existing_files: int,
    expected_status: int,
):
    """Spontaneous uploads are rejected once the current turn already
    holds `max_files` spontaneous uploads (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_files=max_files),
    )
    mock_session_get_by_id_patched.spontaneous_file_count = existing_files
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )

    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    assert response.status_code == expected_status
    if expected_status == 400:
        mock_session_get_by_id_patched.persist_file.assert_not_called()
    else:
        assert (
            mock_session_get_by_id_patched.spontaneous_file_count
            == existing_files + 1
        )


@pytest.mark.parametrize(
    ("existing_files", "expected_status"),
    [
        (19, 200),
        (20, 400),
    ],
)
def test_upload_file_max_files_default(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    existing_files: int,
    expected_status: int,
):
    """When the config leaves max_files unset, the default of 20 applies:
    the 20th file in a turn is allowed, the 21st is rejected."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True),
    )
    mock_session_get_by_id_patched.spontaneous_file_count = existing_files
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )

    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    assert response.status_code == expected_status
    if expected_status == 400:
        mock_session_get_by_id_patched.persist_file.assert_not_called()


@pytest.mark.parametrize(
    ("spec_max_files", "already_uploaded", "expected_status"),
    [
        (1, 0, 200),
        (1, 1, 400),
        (2, 1, 200),
        (2, 2, 400),
        (0, 0, 400),
    ],
)
def test_upload_file_ask_spec_max_files_check(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    spec_max_files: int,
    already_uploaded: int,
    expected_status: int,
):
    """AskFileMessage uploads are capped at the spec's own max_files, even
    when spontaneous uploads are disabled (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=False),
    )
    mock_session_get_by_id_patched.files_spec = {
        "mocked_parent_id": AskFileSpec(
            step_id="mocked_file_spec",
            timeout=1,
            type="file",
            accept=["text/plain"],
            max_files=spec_max_files,
            max_size_mb=10,
        )
    }
    mock_session_get_by_id_patched.spec_file_counts = {
        "mocked_file_spec": already_uploaded
    }
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )

    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params={
            "session_id": mock_session_get_by_id_patched.id,
            "ask_parent_id": "mocked_parent_id",
        },
    )

    assert response.status_code == expected_status
    if expected_status == 400:
        mock_session_get_by_id_patched.persist_file.assert_not_called()


def test_upload_file_generated_elements_do_not_consume_quota(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """Files persisted for assistant-generated elements do not count
    against the spontaneous-upload quota (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_files=1),
    )
    # One generated element already in the session's file store, but no
    # spontaneous upload has happened yet.
    mock_session_get_by_id_patched.files = {
        "generated_id": {"id": "generated_id"}
    }
    mock_session_get_by_id_patched.spontaneous_file_count = 0
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )

    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params={"session_id": mock_session_get_by_id_patched.id},
    )

    assert response.status_code == 200
    mock_session_get_by_id_patched.persist_file.assert_called_once()


def test_upload_file_sequential_asks_do_not_share_quota(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """Two AskFileMessages sent inside the same callback share a parent
    id but have different step ids, so the second ask's first upload is
    not rejected by the first ask's quota (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=False),
    )
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )
    params = {
        "session_id": mock_session_get_by_id_patched.id,
        "ask_parent_id": "mocked_parent_id",
    }

    mock_session_get_by_id_patched.files_spec = {
        "mocked_parent_id": AskFileSpec(
            step_id="mocked_step_one",
            timeout=1,
            type="file",
            accept=["text/plain"],
            max_files=1,
            max_size_mb=10,
        )
    }
    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spec_file_counts == {
        "mocked_step_one": 1
    }

    # The second ask in the same callback: same parent id, new step id.
    mock_session_get_by_id_patched.files_spec = {
        "mocked_parent_id": AskFileSpec(
            step_id="mocked_step_two",
            timeout=1,
            type="file",
            accept=["text/plain"],
            max_files=1,
            max_size_mb=10,
        )
    }
    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spec_file_counts == {
        "mocked_step_one": 1,
        "mocked_step_two": 1,
    }


def test_upload_file_failed_persist_releases_slot(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """A slot reserved for an upload whose persistence then fails is
    given back, so the failed upload does not consume quota
    (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_files=1),
    )
    mock_session_get_by_id_patched.spontaneous_file_count = 0
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        side_effect=RuntimeError("disk full")
    )
    params = {"session_id": mock_session_get_by_id_patched.id}

    failing_client = TestClient(app, raise_server_exceptions=False)
    response = failing_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 500
    assert mock_session_get_by_id_patched.spontaneous_file_count == 0

    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )
    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spontaneous_file_count == 1


def test_upload_file_new_turn_accepts_more_files(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """A new turn resets the spontaneous-upload count: once the turn's
    `max_files` uploads are used, further uploads are rejected until
    the next turn starts, and then they are accepted again
    (GHSA-f3f2-5682-4f8p).

    The turn boundary itself (the socket handler resetting the count
    when a user message is received) is covered in test_session.py;
    here the count is reset directly to simulate that boundary.
    """
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_files=1),
    )
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )
    params = {"session_id": mock_session_get_by_id_patched.id}

    # First file of the turn: accepted.
    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spontaneous_file_count == 1

    # Second file in the same turn: rejected.
    response = test_client.post(
        "/project/file",
        files={"file": ("g.txt", b"y", "text/plain")},
        params=params,
    )
    assert response.status_code == 400
    assert mock_session_get_by_id_patched.spontaneous_file_count == 1

    # The next turn starts (the socket handler calls `start_new_turn`
    # when a user message is received): the count resets and uploads
    # are accepted again.
    mock_session_get_by_id_patched.spontaneous_file_count = 0
    response = test_client.post(
        "/project/file",
        files={"file": ("g.txt", b"y", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spontaneous_file_count == 1


def test_upload_file_ask_retry_after_partial_failure(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """In an AskFileMessage batch, a file that uploaded successfully
    keeps its slot while a failed file's slot is freed, so retrying the
    failed file succeeds instead of hitting the limit
    (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=False),
    )
    mock_session_get_by_id_patched.files_spec = {
        "mocked_parent_id": AskFileSpec(
            step_id="mocked_file_spec",
            timeout=1,
            type="file",
            accept=["text/plain"],
            max_files=2,
            max_size_mb=10,
        )
    }
    mock_session_get_by_id_patched.spec_file_counts = {}
    params = {
        "session_id": mock_session_get_by_id_patched.id,
        "ask_parent_id": "mocked_parent_id",
    }

    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )
    # First file of the batch succeeds and keeps its slot.
    response = test_client.post(
        "/project/file",
        files={"file": ("a.txt", b"a", "text/plain")},
        params=params,
    )
    assert response.status_code == 200

    # Second file fails to persist: its slot is released.
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        side_effect=RuntimeError("disk full")
    )
    failing_client = TestClient(app, raise_server_exceptions=False)
    response = failing_client.post(
        "/project/file",
        files={"file": ("b.txt", b"b", "text/plain")},
        params=params,
    )
    assert response.status_code == 500
    assert mock_session_get_by_id_patched.spec_file_counts == {
        "mocked_file_spec": 1
    }

    # Retrying the failed file succeeds: the good file's slot is
    # untouched and the retry takes the freed slot, not a third one.
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )
    response = test_client.post(
        "/project/file",
        files={"file": ("b.txt", b"b", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spec_file_counts == {
        "mocked_file_spec": 2
    }


def test_upload_file_cancelled_persist_releases_slot(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """A slot reserved for an upload whose persistence is cancelled is
    given back, so the cancelled upload does not consume quota
    (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_files=1),
    )
    mock_session_get_by_id_patched.spontaneous_file_count = 0
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        side_effect=asyncio.CancelledError()
    )
    params = {"session_id": mock_session_get_by_id_patched.id}

    cancelling_client = TestClient(app, raise_server_exceptions=False)
    # The CancelledError is contained by the ASGI layer (the client sees
    # a 500); what matters is that the reserved slot is given back.
    response = cancelling_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 500
    assert mock_session_get_by_id_patched.spontaneous_file_count == 0

    # And the slot is usable again afterwards.
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f", "type": "text/plain", "size": 1}
    )
    response = test_client.post(
        "/project/file",
        files={"file": ("f.txt", b"x", "text/plain")},
        params=params,
    )
    assert response.status_code == 200
    assert mock_session_get_by_id_patched.spontaneous_file_count == 1


def test_upload_file_concurrent_uploads_respect_limit(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
):
    """Two concurrent uploads with max_files=1 do not both pass: the
    slot is reserved atomically before persistence, so exactly one
    succeeds and the other is rejected (GHSA-f3f2-5682-4f8p)."""
    monkeypatch.setattr(
        test_config.features,
        "spontaneous_file_upload",
        SpontaneousFileUploadFeature(enabled=True, max_files=1),
    )
    mock_session_get_by_id_patched.spontaneous_file_count = 0

    async def slow_persist(**kwargs):
        await asyncio.sleep(0.05)
        return {"id": "id", "name": "f", "type": "text/plain", "size": 1}

    mock_session_get_by_id_patched.persist_file = AsyncMock(
        side_effect=slow_persist
    )

    barrier = threading.Barrier(2)
    results = []

    def post_file():
        barrier.wait(timeout=5)
        client = TestClient(app)
        response = client.post(
            "/project/file",
            files={"file": ("f.txt", b"x", "text/plain")},
            params={"session_id": mock_session_get_by_id_patched.id},
        )
        results.append(response.status_code)

    threads = [threading.Thread(target=post_file) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert sorted(results) == [200, 400]
    assert mock_session_get_by_id_patched.spontaneous_file_count == 1


@pytest.mark.parametrize(
    ("stored_type", "expected_type", "expected_disposition"),
    [
        # rendered inline: no script can run from these
        ("image/png", "image/png", "inline"),
        ("IMAGE/JPEG", "image/jpeg", "inline"),
        ("application/pdf", "application/pdf", "inline"),
        ("text/plain", "text/plain; charset=utf-8", "inline"),
        ("audio/mpeg", "audio/mpeg", "inline"),
        ("video/mp4", "video/mp4", "inline"),
        # downloads (CVE-2026-110699)
        ("text/html", "text/html; charset=utf-8", "attachment"),
        ("Text/HTML; charset=utf-8", "text/html; charset=utf-8", "attachment"),
        # a well-formed charset is kept, so non-UTF-8 text decodes correctly
        (
            "text/plain; charset=iso-8859-1",
            "text/plain; charset=iso-8859-1",
            "inline",
        ),
        (
            'text/plain; format=flowed; CHARSET="windows-1252"',
            "text/plain; charset=windows-1252",
            "inline",
        ),
        ("text/plain; charset=a,text/html", "text/plain; charset=utf-8", "inline"),
        ("application/xhtml+xml", "application/xhtml+xml", "attachment"),
        ("image/svg+xml", "image/svg+xml", "attachment"),
        ("text/xml", "text/xml; charset=utf-8", "attachment"),
        ("application/javascript", "application/javascript", "attachment"),
        # XML-based, so possibly scriptable, despite the media prefix
        ("video/x-evil+xml", "video/x-evil+xml", "attachment"),
        ("audio/x-evil+xml", "audio/x-evil+xml", "attachment"),
        # not a single type/subtype token: browsers may honour the last one
        ("video/mp4, text/html", "application/octet-stream", "attachment"),
        ("image/png,text/html", "application/octet-stream", "attachment"),
        ("", "application/octet-stream", "attachment"),
    ],
)
def test_get_file_serves_only_safe_types_inline(
    test_client: TestClient,
    mock_session_get_by_id_patched: Mock,
    tmp_path: pathlib.Path,
    mock_get_current_user: Mock,
    stored_type: str,
    expected_type: str,
    expected_disposition: str,
):
    mock_get_current_user.return_value = mock_session_get_by_id_patched.user
    stored = tmp_path / "stored"
    stored.write_bytes(b"<html><script>alert(1)</script></html>")
    mock_session_get_by_id_patched.files = {
        "fid": {
            "id": "fid",
            "path": stored,
            "name": "upload.bin",
            "type": stored_type,
            "size": 1,
        }
    }

    response = test_client.get(
        f"/project/file/fid?session_id={mock_session_get_by_id_patched.id}"
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == expected_type
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == (
        f'{expected_disposition}; filename="upload.bin"'
    )


def test_get_file_encodes_unsafe_filename(
    test_client: TestClient,
    mock_session_get_by_id_patched: Mock,
    tmp_path: pathlib.Path,
    mock_get_current_user: Mock,
):
    """The uploader picks the name: it must not break out of the header."""
    mock_get_current_user.return_value = mock_session_get_by_id_patched.user
    stored = tmp_path / "stored"
    stored.write_bytes(b"x")
    mock_session_get_by_id_patched.files = {
        "fid": {
            "id": "fid",
            "path": stored,
            "name": 'a"; inline\r\nX-Evil: 1 é.html',
            "type": "text/html",
            "size": 1,
        }
    }

    response = test_client.get(
        f"/project/file/fid?session_id={mock_session_get_by_id_patched.id}"
    )

    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment; filename*=utf-8''")
    assert '"' not in disposition
    assert "\r" not in disposition
    assert "x-evil" not in response.headers


def _locked_and_open_profiles(test_config: ChainlitConfig):
    """`locked` (default) disables uploads, `open` keeps the global config."""
    from chainlit.config import ChainlitConfigOverrides, FeaturesSettings
    from chainlit.types import ChatProfile

    profiles = [
        ChatProfile(
            name="locked",
            markdown_description="",
            default=True,
            config_overrides=ChainlitConfigOverrides(
                features=FeaturesSettings(
                    spontaneous_file_upload=SpontaneousFileUploadFeature(enabled=False)
                )
            ),
        ),
        ChatProfile(name="open", markdown_description=""),
    ]

    async def set_chat_profiles(user, language):
        return profiles

    test_config.code.set_chat_profiles = set_chat_profiles
    test_config.features.spontaneous_file_upload = SpontaneousFileUploadFeature(
        enabled=True, accept=["*/*"]
    )


@pytest.mark.parametrize(
    ("params", "expected_enabled"),
    [
        ({}, False),  # no profile: the default one, like the session gets
        ({"chat_profile": "unknown"}, False),
        ({"chat_profile": "locked"}, False),
        ({"chat_profile": "open"}, True),
    ],
)
def test_project_settings_selects_profile_like_the_session(
    test_client: TestClient,
    test_config: ChainlitConfig,
    params: dict,
    expected_enabled: bool,
):
    """The UI is shown the config the backend enforces for the session."""
    _locked_and_open_profiles(test_config)

    response = test_client.get("/project/settings", params=params)

    assert response.status_code == 200
    features = response.json()["features"]
    assert features["spontaneous_file_upload"]["enabled"] is expected_enabled


@pytest.mark.parametrize(
    ("chat_profile", "expected_status"),
    [("locked", 400), (None, 400), ("unknown", 400), ("open", 200)],
)
def test_upload_through_real_socket_session(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_get_current_user: Mock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    chat_profile,
    expected_status: int,
):
    """End to end: the socket connect handler creates the session, then the
    REST upload is validated against that session's profile config
    (CVE-2026-110699)."""
    import asyncio
    import uuid

    from chainlit.session import WebsocketSession, ws_sessions_id, ws_sessions_sid
    from chainlit.socket import connect

    _locked_and_open_profiles(test_config)
    mock_get_current_user.return_value = None
    monkeypatch.setattr("chainlit.socket.require_login", lambda: False)
    monkeypatch.setattr("chainlit.config.FILES_DIRECTORY", tmp_path)
    session_id = str(uuid.uuid4())
    auth = {
        "sessionId": session_id,
        "clientType": "webapp",
        "chatProfile": chat_profile,
    }

    assert asyncio.run(connect("sid-" + session_id, {}, auth)) is True
    session = WebsocketSession.get_by_id(session_id)
    try:
        assert session is not None
        response = test_client.post(
            "/project/file",
            files={"file": ("login.html", b"<form>", "text/html")},
            params={"session_id": session_id},
        )
        assert response.status_code == expected_status
        # Only the config follows the fallback profile: the session keeps
        # the profile the client requested, also when persisted.
        assert session.chat_profile == chat_profile
        assert session.to_persistable()["chat_profile"] == chat_profile
    finally:
        ws_sessions_id.pop(session_id, None)
        ws_sessions_sid.pop("sid-" + session_id, None)


@pytest.mark.parametrize(
    ("ask_parent_id", "expected_status"),
    [
        (None, 400),  # spontaneous: rejected, as the UI offers no upload
        ("mocked_parent_id", 200),  # AskFileMessage: its own spec applies
    ],
)
def test_upload_without_spontaneous_upload_section(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_session_get_by_id_patched: Mock,
    monkeypatch: pytest.MonkeyPatch,
    ask_parent_id,
    expected_status: int,
):
    """No [features.spontaneous_file_upload] section: the web UI and copilot
    hide uploads, so the backend refuses them too (CVE-2026-110699)."""
    monkeypatch.setattr(test_config.features, "spontaneous_file_upload", None)
    mock_session_get_by_id_patched.files_spec = {
        "mocked_parent_id": AskFileSpec(
            step_id="s",
            timeout=1,
            type="file",
            accept=["text/plain"],
            max_files=1,
            max_size_mb=1,
        )
    }
    mock_session_get_by_id_patched.persist_file = AsyncMock(
        return_value={"id": "id", "name": "f.txt", "type": "text/plain", "size": 1}
    )
    params = {"session_id": mock_session_get_by_id_patched.id}
    if ask_parent_id:
        params["ask_parent_id"] = ask_parent_id

    response = test_client.post(
        "/project/file", files={"file": ("f.txt", b"x", "text/plain")}, params=params
    )

    assert response.status_code == expected_status


def test_connect_refused_when_chat_profiles_callback_raises(
    test_config: ChainlitConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    """A client can make a callback raise through its Accept-Language; the
    session must not then fall back to the global config and escape the
    profile's upload restriction."""
    import asyncio
    import uuid

    from chainlit.callbacks import set_chat_profiles
    from chainlit.session import WebsocketSession
    from chainlit.socket import connect

    _locked_and_open_profiles(test_config)
    profiles_by_language = {"en-US": test_config.code.set_chat_profiles}

    @set_chat_profiles
    async def profiles(user, language):
        return await profiles_by_language[language](user, language)

    monkeypatch.setattr("chainlit.socket.require_login", lambda: False)
    session_id = str(uuid.uuid4())
    auth = {"sessionId": session_id, "clientType": "webapp", "chatProfile": "locked"}

    with pytest.raises(ConnectionRefusedError, match="chat profile"):
        asyncio.run(connect("sid", {"HTTP_ACCEPT_LANGUAGE": "zz"}, auth))

    assert WebsocketSession.get_by_id(session_id) is None


def test_project_settings_degrades_when_chat_profiles_callback_raises(
    test_client: TestClient,
    test_config: ChainlitConfig,
):
    """As before the fix: no profiles and the global features (the
    websocket connection is refused instead)."""
    from chainlit.callbacks import set_chat_profiles

    @set_chat_profiles
    async def profiles(user, language):
        raise RuntimeError("boom")

    response = test_client.get("/project/settings")

    assert response.status_code == 200
    assert response.json()["chatProfiles"] == []


def test_project_translations_file_path_traversal(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Test to prevent file path traversal in project translations."""

    mock_open_inst = mock_open(read_data='{"should_not": "Be readable."}')
    monkeypatch.setattr("builtins.open", mock_open_inst)

    # Attempt to access the file using path traversal
    response = test_client.get(
        "/project/translations", params={"language": "/app/unreadable"}
    )

    # File should never be opened
    assert not mock_open_inst.called

    # Should give error status
    assert response.status_code == 422


def test_project_settings_with_chat_profile_config_overrides(
    test_client: TestClient,
    test_config: ChainlitConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that /project/settings endpoint returns merged configuration when chat_profile is specified."""
    from chainlit.config import (
        ChainlitConfigOverrides,
        FeaturesSettings,
        McpFeature,
        UISettings,
    )
    from chainlit.types import ChatProfile

    # Mock chat profiles with different config overrides
    mock_profiles = [
        ChatProfile(
            name="basic",
            markdown_description="Basic profile without overrides",
            default=True,
        ),
        ChatProfile(
            name="mcp-enabled",
            markdown_description="Profile with MCP enabled",
            config_overrides=ChainlitConfigOverrides(
                features=FeaturesSettings(mcp=McpFeature(enabled=True)),
                ui=UISettings(name="MCP Assistant", default_theme="dark"),
            ),
        ),
        ChatProfile(
            name="light-theme",
            markdown_description="Profile with light theme",
            config_overrides=ChainlitConfigOverrides(
                ui=UISettings(
                    name="Light Theme App",
                    default_theme="light",
                    description="Light theme app",
                )
            ),
        ),
    ]

    # Mock the chat profiles callback
    async def mock_get_chat_profiles(user, language):
        # Use asyncio.sleep to make this truly async
        import asyncio

        await asyncio.sleep(0)
        return mock_profiles

    test_config.code.set_chat_profiles = mock_get_chat_profiles

    # Test 1: Default profile (no overrides)
    response = test_client.get("/project/settings", params={"chat_profile": "basic"})
    assert response.status_code == 200
    config_data = response.json()

    # Should return base configuration without overrides
    assert config_data["ui"]["name"] == test_config.ui.name  # Original name
    assert (
        config_data["features"]["mcp"]["enabled"] == test_config.features.mcp.enabled
    )  # Original MCP setting

    # Test 2: MCP-enabled profile
    response = test_client.get(
        "/project/settings", params={"chat_profile": "mcp-enabled"}
    )
    assert response.status_code == 200
    config_data = response.json()

    # Should return merged configuration with MCP enabled and custom UI
    assert config_data["features"]["mcp"]["enabled"] is True  # Overridden
    assert config_data["ui"]["name"] == "MCP Assistant"  # Overridden
    assert config_data["ui"]["default_theme"] == "dark"  # Overridden

    # Test 3: Light theme profile
    response = test_client.get(
        "/project/settings", params={"chat_profile": "light-theme"}
    )
    assert response.status_code == 200
    config_data = response.json()

    # Should return merged configuration with light theme
    assert config_data["ui"]["default_theme"] == "light"  # Overridden
    assert config_data["ui"]["description"] == "Light theme app"  # Overridden
    assert (
        config_data["features"]["mcp"]["enabled"] == test_config.features.mcp.enabled
    )  # Not overridden

    # Test 4: Non-existent profile (should return base config)
    response = test_client.get(
        "/project/settings", params={"chat_profile": "non-existent"}
    )
    assert response.status_code == 200
    config_data = response.json()

    # Should return base configuration
    assert config_data["ui"]["name"] == test_config.ui.name
    assert config_data["features"]["mcp"]["enabled"] == test_config.features.mcp.enabled

    # Test 5: No profile specified (should return base config)
    response = test_client.get("/project/settings")
    assert response.status_code == 200
    config_data = response.json()

    # Should return base configuration
    assert config_data["ui"]["name"] == test_config.ui.name
    assert config_data["features"]["mcp"]["enabled"] == test_config.features.mcp.enabled


def test_project_settings_config_overrides_serialization(
    test_client: TestClient,
    test_config: ChainlitConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that config_overrides field is not included in serialized chat profiles."""
    from chainlit.config import ChainlitConfigOverrides, FeaturesSettings, McpFeature
    from chainlit.types import ChatProfile

    # Mock chat profile with config overrides
    mock_profile = ChatProfile(
        name="test-profile",
        markdown_description="Test profile",
        config_overrides=ChainlitConfigOverrides(
            features=FeaturesSettings(mcp=McpFeature(enabled=True))
        ),
    )

    async def mock_get_chat_profiles(user, language):
        # Use asyncio.sleep to make this truly async
        import asyncio

        await asyncio.sleep(0)
        return [mock_profile]

    test_config.code.set_chat_profiles = mock_get_chat_profiles

    # Get the project settings
    response = test_client.get(
        "/project/settings", params={"chat_profile": "test-profile"}
    )
    assert response.status_code == 200
    config_data = response.json()

    # Check that chatProfiles are included in the response
    assert "chatProfiles" in config_data
    assert len(config_data["chatProfiles"]) == 1

    # Check that config_overrides is NOT included in the serialized profile
    profile_data = config_data["chatProfiles"][0]
    assert "config_overrides" not in profile_data
    assert profile_data["name"] == "test-profile"
    assert profile_data["markdown_description"] == "Test profile"


def test_project_settings_config_overrides_language(
    test_client: TestClient,
    test_config: ChainlitConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    """Test that localized chat profiles use the right config overrides."""
    from chainlit.config import ChainlitConfigOverrides, FeaturesSettings, McpFeature
    from chainlit.types import ChatProfile

    # Mock chat profile with config overrides
    mock_profile_fr = ChatProfile(
        name="test-profile-fr",
        markdown_description="Test profil",
        config_overrides=ChainlitConfigOverrides(
            features=FeaturesSettings(mcp=McpFeature(enabled=True))
        ),
    )

    mock_profile_en = ChatProfile(
        name="test-profile",
        markdown_description="Test profile",
        config_overrides=ChainlitConfigOverrides(
            features=FeaturesSettings(mcp=McpFeature(enabled=False))
        ),
    )

    async def mock_get_chat_profiles(user, language):
        # Use asyncio.sleep to make this truly async
        import asyncio

        await asyncio.sleep(0)
        if language == "fr-CA":
            return [mock_profile_fr]

        return [mock_profile_en]

    test_config.code.set_chat_profiles = mock_get_chat_profiles

    # Get the project settings in French
    response = test_client.get(
        "/project/settings",
        params={"language": "fr-CA", "chat_profile": "test-profile-fr"},
    )
    assert response.status_code == 200
    config_data = response.json()

    # Check that chatProfiles are included in the response
    assert "chatProfiles" in config_data
    assert len(config_data["chatProfiles"]) == 1

    # Check that config_overrides is NOT included in the serialized profile
    assert config_data["features"]["mcp"]["enabled"] is True  # Overridden

    # Check that the profile_data matches the selected profile.
    profile_data = config_data["chatProfiles"][0]
    assert "config_overrides" not in profile_data
    assert profile_data["name"] == "test-profile-fr"
    assert profile_data["markdown_description"] == "Test profil"

    # Get the project settings in English
    response = test_client.get(
        "/project/settings",
        params={"language": "en-US", "chat_profile": "test-profile"},
    )
    assert response.status_code == 200
    config_data = response.json()

    # Check that chatProfiles are included in the response
    assert "chatProfiles" in config_data
    assert len(config_data["chatProfiles"]) == 1

    # Check that config_overrides is NOT included in the serialized profile
    assert config_data["features"]["mcp"]["enabled"] is False  # Overridden

    # Check that the profile_data matches the selected profile.
    profile_data = config_data["chatProfiles"][0]
    assert "config_overrides" not in profile_data
    assert profile_data["name"] == "test-profile"
    assert profile_data["markdown_description"] == "Test profile"


def test_project_settings_thread_sharing_flag(
    test_client: TestClient,
    test_config: ChainlitConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    # Start with both disabled
    test_config.features.allow_thread_sharing = False
    test_config.code.on_shared_thread_view = None
    resp = test_client.get("/project/settings")
    assert resp.status_code == 200
    assert resp.json().get("threadSharing") is False

    # Enable flag only -> still False (callback missing)
    test_config.features.allow_thread_sharing = True
    test_config.code.on_shared_thread_view = None
    resp = test_client.get("/project/settings")
    assert resp.status_code == 200
    assert resp.json().get("threadSharing") is False

    # Enable callback only -> still False (flag disabled)
    test_config.features.allow_thread_sharing = False

    def dummy_cb(*args, **kwargs):
        return True

    test_config.code.on_shared_thread_view = dummy_cb
    resp = test_client.get("/project/settings")
    assert resp.status_code == 200
    assert resp.json().get("threadSharing") is False

    # Enable both -> True
    test_config.features.allow_thread_sharing = True
    test_config.code.on_shared_thread_view = dummy_cb
    resp = test_client.get("/project/settings")
    assert resp.status_code == 200
    assert resp.json().get("threadSharing") is True


def test_project_settings_forwards_chat_profile_to_starter_categories(
    test_client: TestClient,
    test_config: ChainlitConfig,
    mock_get_current_user: Mock,
):
    """Test that /project/settings forwards chat_profile to set_starter_categories."""
    from chainlit.types import Starter, StarterCategory
    from chainlit.utils import wrap_user_function

    async def _get_starter_categories(user, language, chat_profile):
        if chat_profile == "creative":
            return [
                StarterCategory(
                    label="Writing",
                    starters=[Starter(label="Write a poem", message="poem")],
                ),
            ]
        return [
            StarterCategory(
                label="General",
                starters=[Starter(label="Hello", message="hello")],
            ),
        ]

    test_config.code.set_starter_categories = wrap_user_function(
        _get_starter_categories
    )

    response = test_client.get("/project/settings", params={"chat_profile": "creative"})
    assert response.status_code == 200
    categories = response.json()["starterCategories"]
    assert len(categories) == 1
    assert categories[0]["label"] == "Writing"
    assert categories[0]["starters"][0]["label"] == "Write a poem"

    response = test_client.get("/project/settings")
    assert response.status_code == 200
    categories = response.json()["starterCategories"]
    assert len(categories) == 1
    assert categories[0]["label"] == "General"
    assert categories[0]["starters"][0]["label"] == "Hello"


def test_share_thread_endpoint_sets_flags(
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    # Override current user to match thread author
    from chainlit.server import app as _app, get_current_user as _get_current_user

    author = PersistedUser(
        id="u1",
        createdAt=datetime.datetime.now().isoformat(),
        identifier="author",
    )

    _app.dependency_overrides[_get_current_user] = lambda: author

    # Mock data layer
    from unittest.mock import AsyncMock

    dl = AsyncMock()
    dl.get_thread.return_value = {
        "id": "t1",
        "name": "Thread 1",
        "userIdentifier": "author",
        "metadata": {"other": True},
    }
    dl.get_thread_author.return_value = "author"
    dl.build_debug_url.return_value = ""

    # Ensure data layer is initialized for both server routes and ACL checks
    import chainlit.data as data_mod

    data_mod._data_layer = dl
    data_mod._data_layer_initialized = True

    # Share
    r = test_client.put(
        "/project/thread/share", json={"threadId": "t1", "isShared": True}
    )
    assert r.status_code == 200

    # Validate metadata passed to update_thread includes is_shared and shared_at
    assert dl.update_thread.await_count >= 1
    _, kwargs = dl.update_thread.await_args
    assert kwargs.get("thread_id") == "t1"
    meta = kwargs.get("metadata") or {}
    assert meta.get("is_shared") is True
    assert isinstance(meta.get("shared_at"), str)

    # Unshare
    r = test_client.put(
        "/project/thread/share", json={"threadId": "t1", "isShared": False}
    )
    assert r.status_code == 200
    _, kwargs = dl.update_thread.await_args
    meta = kwargs.get("metadata") or {}
    assert meta.get("is_shared") is False
    assert "shared_at" not in meta

    # Cleanup override and data layer
    del _app.dependency_overrides[_get_current_user]
    data_mod._data_layer = None
    data_mod._data_layer_initialized = False


def test_health_check(test_client: TestClient):
    response = test_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# OAuth callback redirect tests (regression for #1273)
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_oauth_provider(monkeypatch: pytest.MonkeyPatch):
    """Return a mock OAuthProvider and patch it into chainlit.server."""
    from chainlit.user import User

    provider = Mock()
    provider.id = "github"
    provider.get_token = AsyncMock(return_value="mock_token")
    provider.get_user_info = AsyncMock(
        return_value=({"login": "user"}, User(identifier="user"))
    )
    monkeypatch.setattr("chainlit.server.get_oauth_provider", lambda _: provider)
    return provider


def test_oauth_callback_provider_error_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """Provider-returned error param already redirects — guard the existing path."""
    test_config.code.oauth_callback = AsyncMock()
    response = test_client.get(
        "/auth/oauth/github/callback?error=access_denied",
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "error=oauthSignin" in response.headers["location"]


def test_oauth_callback_missing_code_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """Missing code/state → redirect instead of 400 JSON (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock()
    response = test_client.get(
        "/auth/oauth/github/callback",
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "error=oauthSignin" in response.headers["location"]


def test_oauth_callback_invalid_state_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """Invalid state cookie → redirect instead of 401 JSON (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock()
    # No oauth_state cookie set, so state validation will fail
    response = test_client.get(
        "/auth/oauth/github/callback?code=fake_code&state=fake_state",
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "error=oauthSignin" in response.headers["location"]


def test_oauth_callback_get_token_error_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """get_token exception → redirect instead of 500 (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock()
    mock_oauth_provider.get_token = AsyncMock(side_effect=Exception("provider down"))
    response = test_client.get(
        "/auth/oauth/github/callback?code=fake_code&state=valid_state",
        cookies={"oauth_state": "valid_state"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "error=oauthSignin" in response.headers["location"]


def test_oauth_callback_none_user_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """oauth_callback returns None → redirect instead of 401 JSON (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock(return_value=None)
    response = test_client.get(
        "/auth/oauth/github/callback?code=fake_code&state=valid_state",
        cookies={"oauth_state": "valid_state"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "error=oauthSignin" in response.headers["location"]


# ---------------------------------------------------------------------------
# Azure AD hybrid flow redirect tests (regression for #1273)
# ---------------------------------------------------------------------------


def test_oauth_azure_hf_callback_missing_code_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """Missing code in Azure hybrid flow → redirect instead of 400 JSON (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock()
    response = test_client.post(
        "/auth/oauth/azure-ad-hybrid/callback",
        data={},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "error=oauthSignin" in response.headers["location"]


def test_oauth_azure_hf_callback_form_error_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
    caplog: pytest.LogCaptureFixture,
):
    """Azure posts errors as form fields (response_mode=form_post), not query params."""
    test_config.code.oauth_callback = AsyncMock()
    with caplog.at_level(logging.WARNING, logger="chainlit"):
        response = test_client.post(
            "/auth/oauth/azure-ad-hybrid/callback",
            data={"error": "access_denied"},
            follow_redirects=False,
        )
    assert response.status_code == 303
    assert "error=oauthSignin" in response.headers["location"]
    assert any(
        "returned error: access_denied" in record.getMessage()
        for record in caplog.records
    )


def test_oauth_azure_hf_callback_get_token_error_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """get_token exception in Azure hybrid flow → redirect instead of 500 (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock()
    mock_oauth_provider.get_token = AsyncMock(side_effect=Exception("provider down"))
    response = test_client.post(
        "/auth/oauth/azure-ad-hybrid/callback",
        data={"code": "fake_code"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "error=oauthSignin" in response.headers["location"]


def test_oauth_azure_hf_callback_none_user_redirects(
    test_client: TestClient,
    test_config,
    mock_oauth_provider,
):
    """oauth_callback returns None in Azure hybrid flow → redirect (regression for #1273)."""
    test_config.code.oauth_callback = AsyncMock(return_value=None)
    response = test_client.post(
        "/auth/oauth/azure-ad-hybrid/callback",
        data={"code": "fake_code"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "error=oauthSignin" in response.headers["location"]


async def _request_and_drain_tasks(
    monkeypatch: pytest.MonkeyPatch, method: str, payload: dict
) -> httpx.Response:
    """Send one ASGI request on *this* coroutine's own event loop, and await
    any bare `asyncio.create_task` scheduled while handling it.

    `update_thread_element` persists through a fire-and-forget
    `asyncio.create_task(data_layer.create_element(...))` (see
    `Element._create`), not an awaited call. A synchronous `TestClient`
    request runs on a separate portal thread/loop that is torn down right
    after the response is sent, so asserting against the data layer
    immediately afterwards races that detached task -- it may not have run
    yet, and the assertion would pass or fail by luck rather than by what
    the code actually does. Running the request via `httpx.ASGITransport`
    keeps everything on the current (test) event loop, so the created task
    can be awaited explicitly before any assertion.
    """
    created_tasks: list[asyncio.Task] = []
    real_create_task = asyncio.create_task

    def tracking_create_task(coro, *args, **kwargs):
        task = real_create_task(coro, *args, **kwargs)
        created_tasks.append(task)
        return task

    monkeypatch.setattr("asyncio.create_task", tracking_create_task)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.request(method, "/project/element", json=payload)

    if created_tasks:
        await asyncio.gather(*created_tasks)

    return response


class TestElementEndpointsThreadAuthorization:
    """PUT/DELETE /project/element must not act on another user's thread.

    Bob's session is valid and his own; the element payload names a thread
    that may or may not belong to him.
    """

    OWN_THREAD = "bob-thread"
    OTHER_OWN_THREAD = "bob-older-thread"
    FOREIGN_THREAD = "alice-thread"
    SESSION_ID = "bob-session"
    ALICE_ELEMENT_ID = "alice-elem-id"

    @pytest.fixture
    def bob(self) -> PersistedUser:
        return PersistedUser(
            id="bob_id",
            createdAt=datetime.datetime.now().isoformat(),
            identifier="bob",
        )

    @pytest.fixture(autouse=True)
    def as_bob(self, bob: PersistedUser):
        app.dependency_overrides[get_current_user] = lambda: bob
        yield
        del app.dependency_overrides[get_current_user]

    @pytest.fixture(autouse=True)
    def bob_session(
        self,
        bob: PersistedUser,
        mock_session_factory: Callable[..., Mock],
        monkeypatch: pytest.MonkeyPatch,
    ) -> Mock:
        session = mock_session_factory(
            id=self.SESSION_ID, user=bob, thread_id=self.OWN_THREAD
        )
        session.persist_file = AsyncMock(return_value={"id": "chainlit-key"})
        monkeypatch.setattr(
            "chainlit.session.WebsocketSession.get_by_id",
            lambda sid: session if sid == self.SESSION_ID else None,
        )
        return session

    @pytest.fixture(autouse=True)
    def data_layer(self, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
        data_layer = AsyncMock()
        owners = {
            self.FOREIGN_THREAD: "alice",
            self.OWN_THREAD: "bob",
            self.OTHER_OWN_THREAD: "bob",
        }
        data_layer.get_thread_author.side_effect = lambda thread_id: owners.get(
            thread_id
        )
        # Not stored in the requested thread, as a thread-scoped layer reports
        # an element of another thread.
        data_layer.get_element.return_value = None
        for target in (
            "chainlit.server.get_data_layer",
            "chainlit.data.acl.get_data_layer",
            "chainlit.element.get_data_layer",
        ):
            monkeypatch.setattr(target, lambda: data_layer)
        return data_layer

    def _payload(self, thread_id: str | None, element_id: str = "element-id") -> dict:
        element: dict = {
            "id": element_id,
            "type": "custom",
            "forId": "step-id",
            "name": "custom",
            "display": "inline",
            "props": {"key": "value"},
        }
        if thread_id is not None:
            element["threadId"] = thread_id
        return {"sessionId": self.SESSION_ID, "element": element}

    # -- A custom data layer that looks elements up by id alone ----------
    # It reports the element in Alice's thread even when asked for Bob's, so
    # the server refuses before an id-only delete or upsert could reach it.

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_refuses_element_a_data_layer_reports_in_another_thread(
        self, method: str, test_client: TestClient, data_layer: AsyncMock
    ):
        data_layer.get_element.side_effect = lambda thread_id, element_id: {
            "id": element_id,
            "threadId": self.FOREIGN_THREAD,
        }

        response = test_client.request(
            method,
            "/project/element",
            json=self._payload(self.OWN_THREAD, element_id=self.ALICE_ELEMENT_ID),
        )

        assert response.status_code == 404
        data_layer.create_element.assert_not_called()
        data_layer.delete_element.assert_not_called()

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    async def test_failing_get_element_does_not_block_the_owner(
        self,
        method: str,
        data_layer: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A custom layer whose `get_element` raises keeps working as before
        the lookup was added; the thread check and scoping still apply."""
        data_layer.get_element.side_effect = TypeError("broken get_element")

        response = await _request_and_drain_tasks(
            monkeypatch, method, self._payload(self.OWN_THREAD)
        )

        assert response.status_code == 200
        if method == "DELETE":
            data_layer.delete_element.assert_awaited_once_with(
                "element-id", self.OWN_THREAD
            )
        else:
            data_layer.create_element.assert_awaited_once()
            (element,) = data_layer.create_element.await_args.args
            assert element.thread_id == self.OWN_THREAD

    @pytest.mark.parametrize("stored_thread", [OWN_THREAD, None])
    def test_allows_element_a_data_layer_reports_in_the_same_thread(
        self, stored_thread: str | None, test_client: TestClient, data_layer: AsyncMock
    ):
        """Including a stored element without `threadId` (back-compat)."""
        data_layer.get_element.return_value = {
            "id": "element-id",
            "threadId": stored_thread,
        }

        response = test_client.request(
            "DELETE", "/project/element", json=self._payload(self.OWN_THREAD)
        )

        assert response.status_code == 200
        data_layer.delete_element.assert_awaited_once_with(
            "element-id", self.OWN_THREAD
        )

    # -- Case 1: the reported exploit -----------------------------------
    # A valid session of Bob's own, but the body names Alice's thread.

    def test_delete_refuses_foreign_thread(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        response = test_client.request(
            "DELETE", "/project/element", json=self._payload(self.FOREIGN_THREAD)
        )

        assert response.status_code == 401
        data_layer.delete_element.assert_not_called()

    def test_update_refuses_foreign_thread(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        response = test_client.put(
            "/project/element", json=self._payload(self.FOREIGN_THREAD)
        )

        assert response.status_code == 401
        data_layer.create_element.assert_not_called()

    # -- Case 2: own-thread bypass ---------------------------------------
    # The body names Bob's own session thread (or omits threadId
    # entirely), but the element id is one of Alice's. The request must be
    # allowed -- it is the data layer's job (see test_sql_alchemy.py /
    # test_chainlit_data_layer.py) to refuse to move or delete a row that
    # belongs to another thread -- but it must stay scoped to Bob's thread.

    def test_delete_own_thread_scopes_to_session_thread(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        response = test_client.request(
            "DELETE",
            "/project/element",
            json=self._payload(self.OWN_THREAD, element_id=self.ALICE_ELEMENT_ID),
        )

        assert response.status_code == 200
        data_layer.delete_element.assert_awaited_once_with(
            self.ALICE_ELEMENT_ID, self.OWN_THREAD
        )

    async def test_update_own_thread_scopes_to_session_thread(
        self, monkeypatch: pytest.MonkeyPatch, data_layer: AsyncMock
    ):
        response = await _request_and_drain_tasks(
            monkeypatch,
            "PUT",
            self._payload(self.OWN_THREAD, element_id=self.ALICE_ELEMENT_ID),
        )

        assert response.status_code == 200
        data_layer.create_element.assert_called_once()
        element = data_layer.create_element.call_args.args[0]
        assert element.id == self.ALICE_ELEMENT_ID
        assert element.thread_id == self.OWN_THREAD

    def test_delete_missing_thread_id_defaults_to_session_thread(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        payload = self._payload(None, element_id=self.ALICE_ELEMENT_ID)

        response = test_client.request("DELETE", "/project/element", json=payload)

        assert response.status_code == 200
        data_layer.delete_element.assert_awaited_once_with(
            self.ALICE_ELEMENT_ID, self.OWN_THREAD
        )

    async def test_update_missing_thread_id_defaults_to_session_thread(
        self, monkeypatch: pytest.MonkeyPatch, data_layer: AsyncMock
    ):
        payload = self._payload(None, element_id=self.ALICE_ELEMENT_ID)

        response = await _request_and_drain_tasks(monkeypatch, "PUT", payload)

        assert response.status_code == 200
        data_layer.create_element.assert_called_once()
        element = data_layer.create_element.call_args.args[0]
        assert element.thread_id == self.OWN_THREAD

    # -- Case 3: another thread the caller genuinely owns ----------------

    def test_delete_in_another_thread_of_the_caller(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        """Elements of the caller's own earlier threads remain manageable."""
        response = test_client.request(
            "DELETE", "/project/element", json=self._payload(self.OTHER_OWN_THREAD)
        )

        assert response.status_code == 200
        data_layer.delete_element.assert_awaited_once_with(
            "element-id", self.OTHER_OWN_THREAD
        )

    async def test_update_in_another_thread_of_the_caller(
        self, monkeypatch: pytest.MonkeyPatch, data_layer: AsyncMock
    ):
        response = await _request_and_drain_tasks(
            monkeypatch, "PUT", self._payload(self.OTHER_OWN_THREAD)
        )

        assert response.status_code == 200
        data_layer.create_element.assert_called_once()
        element = data_layer.create_element.call_args.args[0]
        assert element.thread_id == self.OTHER_OWN_THREAD

    # -- Case 5: the session's own thread may not be persisted yet -------

    def test_authorization_lookup_skipped_for_own_thread(
        self, test_client: TestClient, data_layer: AsyncMock
    ):
        """A session's own thread can be brand new and not yet have a row
        in the data layer (e.g. before the first message is sent). Acting
        on it must not go through a `get_thread_author` lookup, which would
        otherwise see a thread that doesn't exist yet and 404."""
        data_layer.get_thread_author.side_effect = None
        data_layer.get_thread_author.return_value = None

        response = test_client.request(
            "DELETE", "/project/element", json=self._payload(self.OWN_THREAD)
        )

        assert response.status_code == 200
        data_layer.get_thread_author.assert_not_called()


class TestElementEndpointsNoLoginBackCompat:
    """Back-compat (case 4): an app running with no login has no
    `current_user` to compare threads against, and often no data layer
    either -- neither mismatch must raise.
    """

    SESSION_ID = "anon-session"

    @pytest.fixture(autouse=True)
    def as_anonymous(self):
        app.dependency_overrides[get_current_user] = lambda: None
        yield
        del app.dependency_overrides[get_current_user]

    @pytest.fixture(autouse=True)
    def anon_session(
        self,
        mock_session_factory: Callable[..., Mock],
        monkeypatch: pytest.MonkeyPatch,
    ) -> Mock:
        session = mock_session_factory(
            id=self.SESSION_ID, user=None, thread_id="anon-thread"
        )
        session.persist_file = AsyncMock(return_value={"id": "chainlit-key"})
        monkeypatch.setattr(
            "chainlit.session.WebsocketSession.get_by_id",
            lambda sid: session if sid == self.SESSION_ID else None,
        )
        monkeypatch.setattr("chainlit.server.get_data_layer", lambda: None)
        monkeypatch.setattr("chainlit.data.acl.get_data_layer", lambda: None)
        monkeypatch.setattr("chainlit.element.get_data_layer", lambda: None)
        return session

    def _payload(self, thread_id: str) -> dict:
        return {
            "sessionId": self.SESSION_ID,
            "element": {
                "id": "element-id",
                "type": "custom",
                "threadId": thread_id,
                "forId": "step-id",
                "name": "custom",
                "display": "inline",
                "props": {},
            },
        }

    def test_delete_mismatched_thread_does_not_raise(self, test_client: TestClient):
        response = test_client.request(
            "DELETE", "/project/element", json=self._payload("someone-elses-thread")
        )

        assert response.status_code == 200

    def test_update_mismatched_thread_does_not_raise(self, test_client: TestClient):
        response = test_client.put(
            "/project/element", json=self._payload("someone-elses-thread")
        )

        assert response.status_code == 200
