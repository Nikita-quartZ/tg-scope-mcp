import pytest

from tg_scope.adapters.demo import example
from tg_scope.adapters.vault import Account, Vault
from tg_scope.domain.models import Denied


def test_persistent_private_state(tmp_path):
    path = tmp_path / "test.vault"
    example_account = Account(
        api_id=1, api_hash="fake_api_hash", session="dummy_session", owner=0, namespace="test"
    )
    password = "a disposable test phrase"
    store = Vault.create(path, password, example_account)
    assert not store.load().grants
    store.save(example())
    for private in ("dummy_session", "fake_api_hash", "product", password):
        assert private not in path.read_text()
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(Denied):
        Vault.unlock(path, "wrong")
    assert Vault.unlock(path, password).load() == example()
    with pytest.raises(Denied):
        Vault.create(path, password, example_account)
