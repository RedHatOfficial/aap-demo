"""Exercise the real OS credential store on a disposable host with synthetic data."""

from __future__ import annotations

import json
import os
import uuid

import pytest

from aap_demo.cli import main
from aap_demo.cluster import developer_subscription as dev
from aap_demo.core import secrets
from aap_demo.core.secrets import SecretStore


@pytest.mark.skipif(
    os.environ.get("AAP_DEMO_TEST_NATIVE_KEYRING") != "1",
    reason="requires an unlocked credential store on a disposable test host",
)
def test_subscription_login_survives_a_new_store_and_can_be_cleared(monkeypatch, tmp_path):
    import keyring
    import keyring.core

    original = keyring.get_keyring()
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND")
    # Windows can move sibling accounts when storing a credential. Isolate the
    # entire service (including the name index), not just the account name.
    monkeypatch.setattr(secrets, "SERVICE", "aap-demo-test-" + uuid.uuid4().hex)
    env = {"AAP_DEMO_DIR": str(tmp_path), "AAP_DEMO_SKIP_MIGRATION": "1"}
    login = json.dumps(
        {"subscriptions_username": "ci-user", "subscriptions_password": uuid.uuid4().hex}
    )
    try:
        keyring.core.init_backend()
        store = SecretStore().native()
        try:
            store.set(dev.LOGIN, login)
            assert SecretStore().native().get(dev.LOGIN) == login
            assert main.run(["config", "--clear-credentials"], env=env) == 0
            assert SecretStore().native().get(dev.LOGIN) is None
            assert main.run(["config", "--clear-credentials"], env=env) == 0
        finally:
            store.delete(dev.LOGIN)
            backend = store._resolve()
            if backend.get_password(secrets.SERVICE, "__index__") is not None:
                backend.delete_password(secrets.SERVICE, "__index__")
    finally:
        keyring.set_keyring(original)
