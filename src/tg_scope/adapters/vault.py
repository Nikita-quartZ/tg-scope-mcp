"""Хранилище владельца, которое открывается только при запуске службы."""

import base64
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from pydantic import Field

from tg_scope.adapters.storage import read_private, write_private
from tg_scope.domain.models import Denied, Model, Policy


class Account(Model):
    api_id: int
    api_hash: str = Field(repr=False)
    session: str = Field(repr=False)
    owner: int
    namespace: str
    label: str = "Основной"


class Contents(Model):
    account: Account
    policy: Policy


class Envelope(Model):
    salt: str
    payload: str


def key_for(password: str, salt: bytes) -> Fernet:
    kdf = Argon2id(salt=salt, length=32, iterations=3, lanes=4, memory_cost=65536)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(password.encode())))


class Vault:
    def __init__(self, path: Path, key: Fernet, salt: bytes, account: Account) -> None:
        self.path = path
        self._key = key
        self._salt = salt
        self.account = account
        self._current: Envelope | None = None

    @classmethod
    def create(cls, path: Path, password: str, account: Account) -> "Vault":
        if path.exists() or len(password) < 12:
            raise Denied
        salt = os.urandom(16)
        store = cls(path, key_for(password, salt), salt, account)
        store.save(Policy(account=account.owner))
        return store

    @classmethod
    def unlock(cls, path: Path, password: str) -> "Vault":
        envelope = Envelope.model_validate_json(read_private(path))
        salt = bytes.fromhex(envelope.salt)
        key = key_for(password, salt)
        try:
            data = Contents.model_validate_json(key.decrypt(envelope.payload))
        except InvalidToken:
            raise Denied from None
        vault = cls(path, key, salt, data.account)
        vault._current = envelope
        return vault

    def create_profile(self, account: Account) -> "Vault":
        if not account.namespace.isalnum() or account.owner == self.account.owner:
            raise Denied
        path = self.path.with_name(f"profile-{account.namespace}.vault")
        if path.exists():
            raise Denied
        other = Vault(path, self._key, self._salt, account)
        other.save(Policy(account=account.owner))
        return other

    def load(self) -> Policy:
        envelope = Envelope.model_validate_json(read_private(self.path))
        if envelope != self._current:
            raise Denied
        data = Contents.model_validate_json(self._key.decrypt(envelope.payload))
        if data.account != self.account or data.policy.account != self.account.owner:
            raise Denied
        return data.policy

    def save(self, policy: Policy) -> None:
        if policy.account != self.account.owner:
            raise Denied
        data = Contents(account=self.account, policy=policy)
        payload = self._key.encrypt(data.model_dump_json().encode()).decode("ascii")
        envelope = Envelope(salt=self._salt.hex(), payload=payload)
        write_private(self.path, envelope)
        self._current = envelope
