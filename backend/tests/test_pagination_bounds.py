"""Thread pagination bounds: web endpoint vs Python data-layer callers."""

import datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from chainlit.auth import get_current_user
from chainlit.server import app
from chainlit.types import (
    GetThreadsRequest,
    PageInfo,
    PaginatedResponse,
    Pagination,
    ThreadsRequestPagination,
)
from chainlit.user import PersistedUser


def test_python_pagination_accepts_zero_and_has_no_upper_bound():
    assert Pagination(first=0).first == 0
    assert Pagination(first=1).first == 1
    assert Pagination(first=5000).first == 5000
    assert Pagination(first=2147483647).first == 2147483647
    with pytest.raises(ValidationError):
        Pagination(first=-1)


def test_threads_request_pagination_is_bounded():
    assert ThreadsRequestPagination(first=1).first == 1
    assert ThreadsRequestPagination(first=1000).first == 1000
    for value in (0, 1001, 2147483647):
        with pytest.raises(ValidationError):
            ThreadsRequestPagination(first=value)
    with pytest.raises(ValidationError):
        GetThreadsRequest(pagination={"first": 1001}, filter={})


def test_python_pagination_with_large_first_passes_without_bounds():
    # The data-layer API accepts whatever callers passed before; only the
    # HTTP request model bounds the page size.
    assert Pagination(first=5000).first == 5000


@pytest.fixture
def bob():
    return PersistedUser(
        id="bob_id",
        createdAt=datetime.datetime.now().isoformat(),
        identifier="bob",
    )


@pytest.fixture
def client(bob):
    app.dependency_overrides[get_current_user] = lambda: bob
    try:
        yield TestClient(app, base_url="http://internal:8000")
    finally:
        del app.dependency_overrides[get_current_user]


def make_data_layer():
    class FakeDataLayer:
        def __init__(self):
            self.calls = []

        async def list_threads(self, pagination, filters):
            self.calls.append((pagination, filters))
            return PaginatedResponse(
                pageInfo=PageInfo(hasNextPage=False, startCursor=None, endCursor=None),
                data=[],
            )

    return FakeDataLayer()


def test_project_threads_endpoint_rejects_out_of_range_first(client, monkeypatch):
    data_layer = make_data_layer()
    monkeypatch.setattr("chainlit.server.get_data_layer", lambda: data_layer)

    for value in (0, 1001, 2147483647):
        response = client.post(
            "/project/threads",
            json={"pagination": {"first": value}, "filter": {}},
        )
        assert response.status_code == 422, (value, response.text)
    assert data_layer.calls == []


def test_project_threads_endpoint_accepts_bounded_first(client, monkeypatch):
    data_layer = make_data_layer()
    monkeypatch.setattr("chainlit.server.get_data_layer", lambda: data_layer)

    response = client.post(
        "/project/threads",
        json={"pagination": {"first": 1000}, "filter": {}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["pageInfo"]["hasNextPage"] is False
    assert len(data_layer.calls) == 1
    assert data_layer.calls[0][0].first == 1000
