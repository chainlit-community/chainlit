"""Thread pagination bounds."""

import pytest
from pydantic import ValidationError

from chainlit.types import Pagination


def test_pagination_first_is_bounded():
    assert Pagination(first=1).first == 1
    assert Pagination(first=1000).first == 1000
    with pytest.raises(ValidationError):
        Pagination(first=0)
    with pytest.raises(ValidationError):
        Pagination(first=1001)
    with pytest.raises(ValidationError):
        Pagination(first=2147483647)
