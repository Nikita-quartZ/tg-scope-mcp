import pytest

from tg_scope.adapters.demo import example
from tg_scope.adapters.storage import FilePolicies


@pytest.fixture
def policies(tmp_path):
    store = FilePolicies(tmp_path, 0)
    store.save(example())
    return store
