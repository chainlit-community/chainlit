"""One place to apply chat profile overrides (`ChainlitConfig.for_profile`)
and one way to read the resulting config (`get_session_config`)."""

import ast
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

import chainlit
from chainlit.config import (
    ChainlitConfig,
    ChainlitConfigOverrides,
    FeaturesSettings,
    ProjectSettings,
    UISettings,
    get_session_config,
)
from chainlit.context import init_http_context, init_ws_context
from chainlit.emitter import ChainlitEmitter
from chainlit.session import WebsocketSession, ws_sessions_id, ws_sessions_sid
from chainlit.step import Step, check_add_step_in_cot
from chainlit.types import ChatProfile
from chainlit.user import PersistedUser


def _profile(overrides=None) -> ChatProfile:
    return ChatProfile(
        name="profile", markdown_description="", config_overrides=overrides
    )


@pytest.fixture
def overridden_config(test_config: ChainlitConfig) -> ChainlitConfig:
    """The opposite of the global config for each setting read in a session."""
    test_config.features.favorites = False
    test_config.features.auto_tag_thread = True
    test_config.project.persist_user_env = False
    test_config.ui.cot = "full"
    return test_config.for_profile(
        _profile(
            ChainlitConfigOverrides(
                features=FeaturesSettings(favorites=True, auto_tag_thread=False),
                project=ProjectSettings(persist_user_env=True),
                ui=UISettings(name=test_config.ui.name, cot="hidden"),
            )
        )
    )


@pytest.fixture
def make_session():
    sessions = []

    def make(config=None) -> WebsocketSession:
        session = WebsocketSession(
            id=f"session_config_{len(sessions)}",
            socket_id=f"socket_config_{len(sessions)}",
            emit=AsyncMock(),
            emit_call=AsyncMock(),
            user_env={"KEY": "secret"},
            client_type="webapp",
            chat_profile="profile",
            config=config,
        )
        sessions.append(session)
        return session

    yield make

    for session in sessions:
        ws_sessions_id.pop(session.id, None)
        ws_sessions_sid.pop(session.socket_id, None)


class TestForProfile:
    def test_no_profile_is_the_config_itself(self, test_config):
        assert test_config.for_profile(None) is test_config

    def test_profile_without_overrides_is_the_config_itself(self, test_config):
        assert test_config.for_profile(_profile()) is test_config

    def test_overrides_are_applied_to_a_copy(self, test_config):
        test_config.features.favorites = False

        effective = test_config.for_profile(
            _profile(ChainlitConfigOverrides(features=FeaturesSettings(favorites=True)))
        )

        assert effective.features.favorites is True
        assert test_config.features.favorites is False

    def test_callbacks_are_shared(self, test_config):
        effective = test_config.for_profile(
            _profile(ChainlitConfigOverrides(features=FeaturesSettings(favorites=True)))
        )

        assert effective is not test_config
        assert effective.code is test_config.code

    def test_invalid_overrides_raise(self, test_config):
        overrides = ChainlitConfigOverrides.model_construct(
            ui=UISettings.model_construct(name="app", cot="not-a-mode")
        )

        with pytest.raises(ValidationError):
            test_config.for_profile(_profile(overrides))


class TestGetSessionConfig:
    def test_explicit_session(self, test_config, overridden_config, make_session):
        assert get_session_config(make_session(overridden_config)) is overridden_config

    def test_session_without_resolved_config_reads_global(
        self, test_config, overridden_config, make_session
    ):
        """Also when the app has a profile with overrides by the session's
        profile name: only `resolve_session_config` applies them."""
        test_config.code.set_chat_profiles = AsyncMock(
            return_value=[_profile(ChainlitConfigOverrides(ui=overridden_config.ui))]
        )
        session = make_session()

        assert session.config is test_config
        assert get_session_config(session) is test_config
        assert session.get_config() is test_config

    def test_session_get_config_is_the_same_read(self, overridden_config, make_session):
        assert make_session(overridden_config).get_config() is overridden_config

    async def test_context_session(self, overridden_config, make_session):
        init_ws_context(make_session(overridden_config))

        assert get_session_config() is overridden_config

    async def test_http_session_reads_global(self, test_config):
        init_http_context()

        assert get_session_config() is test_config

    def test_no_context_reads_global(self, test_config):
        assert get_session_config() is test_config

    def test_session_class_overriding_get_config_decides(
        self, test_config, overridden_config, make_session, monkeypatch
    ):
        """An integration's session class that overrides `get_config()` keeps
        deciding its config, also for reads that go through the accessor."""
        session = make_session()
        monkeypatch.setattr(type(session), "get_config", lambda self: overridden_config)

        assert session.config is test_config
        assert get_session_config(session) is overridden_config


class TestOverridesHonouredInSession:
    """Each of these settings used to be read from the global config, so a
    chat profile's override only changed what the UI showed."""

    async def test_ui_cot(self, overridden_config, make_session):
        init_ws_context(make_session(overridden_config))

        assert check_add_step_in_cot(Step(name="tool", type="tool")) is False

    async def test_ui_cot_global_without_overrides(self, test_config, make_session):
        init_ws_context(make_session())

        assert check_add_step_in_cot(Step(name="tool", type="tool")) is True

    @pytest.mark.parametrize(("overridden", "expected"), [(True, True), (False, False)])
    async def test_features_favorites(
        self,
        test_config,
        overridden_config,
        make_session,
        monkeypatch,
        overridden,
        expected,
    ):
        from chainlit.socket import fetch_favorites

        session = make_session(overridden_config if overridden else None)
        session.user = PersistedUser(id="u1", createdAt="now", identifier="user")
        data_layer = AsyncMock()
        data_layer.get_favorite_steps.return_value = []
        monkeypatch.setattr("chainlit.socket.get_data_layer", lambda: data_layer)

        await fetch_favorites(session.socket_id)

        assert data_layer.get_favorite_steps.called is expected

    @pytest.mark.parametrize(
        ("overridden", "expected_tags"), [(True, None), (False, ["profile"])]
    )
    async def test_features_auto_tag_thread(
        self,
        test_config,
        overridden_config,
        make_session,
        monkeypatch,
        overridden,
        expected_tags,
    ):
        session = make_session(overridden_config if overridden else None)
        session.flush_method_queue = AsyncMock()
        data_layer = AsyncMock()
        monkeypatch.setattr("chainlit.emitter.get_data_layer", lambda: data_layer)

        await ChainlitEmitter(session).flush_thread_queues("hello")

        assert data_layer.update_thread.await_args.kwargs["tags"] == expected_tags

    @pytest.mark.parametrize(
        ("overridden", "expected_env"), [(True, {"KEY": "secret"}), (False, {})]
    )
    def test_project_persist_user_env(
        self,
        test_config,
        overridden_config,
        make_session,
        monkeypatch,
        overridden,
        expected_env,
    ):
        from chainlit.user_session import user_sessions

        session = make_session(overridden_config if overridden else None)
        monkeypatch.setitem(user_sessions, session.id, {"env": session.user_env})

        assert session.to_persistable()["env"] == expected_env

    async def test_features_audio_and_its_callbacks(
        self, test_config, make_session, monkeypatch
    ):
        """The audio handlers read the setting and the callback from the
        session's config, as they did before `get_session_config`."""
        from chainlit.config import AudioFeature
        from chainlit.socket import audio_start

        session_config = test_config.with_overrides(None)
        test_config.features.audio = AudioFeature(enabled=False)
        test_config.code.on_audio_start = AsyncMock(return_value=True)
        session_config.features.audio = AudioFeature(enabled=True)
        session_config.code.on_audio_start = AsyncMock(return_value=True)
        monkeypatch.setattr("chainlit.socket.config", test_config)
        session = make_session(session_config)

        await audio_start(session.socket_id)

        session_config.code.on_audio_start.assert_awaited_once()
        test_config.code.on_audio_start.assert_not_awaited()


def test_overrides_are_applied_in_one_place():
    """A second `with_overrides` call site is a second place where a profile's
    overrides can be applied differently, or forgotten. Use
    `config.for_profile(profile)` and `get_session_config()` instead."""
    package = Path(chainlit.__file__).parent
    callers = []
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "with_overrides"
                ):
                    callers.append(f"{path.relative_to(package)}:{function.name}")

    assert callers == ["config.py:for_profile"]
