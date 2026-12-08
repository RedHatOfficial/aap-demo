"""Exercise the real OS credential store on a disposable host with synthetic data.

On macOS, run this opt-in test with Python 3.13 or earlier. The current keyring
backend can return Security error -50 under Python 3.15; the regular unit suite
remains valid on newer Python versions.
"""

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
def test_subscription_login_survives_a_new_store_and_can_be_cleared(app_ctx, monkeypatch, tmp_path):
    import keyring
    import keyring.core

    original = keyring.get_keyring()
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND")
    # Windows can move sibling accounts when storing a credential. Isolate the
    # entire service (including the name index), not just the account name.
    monkeypatch.setattr(secrets, "SERVICE", "aap-demo-test-" + uuid.uuid4().hex)
    env = {"AAP_DEMO_DIR": str(tmp_path), "AAP_DEMO_SKIP_MIGRATION": "1"}
    login = {"subscriptions_username": "ci-user", "subscriptions_password": uuid.uuid4().hex}
    offer = {
        "product_name": "Red Hat Ansible Automation Platform",
        "subscription_name": dev.INDIVIDUAL,
        "subscription_id": "ci-id",
        "valid_key": True,
    }
    requests = []

    def controller(*, endpoint, body):
        requests.append(endpoint)
        if endpoint == "subscriptions/":
            assert json.loads(body) == login
            return 200, [offer]
        assert endpoint == "attach/" and json.loads(body) == {"subscription_id": "ci-id"}
        return 200, offer

    try:
        keyring.core.init_backend()
        store = SecretStore().native()
        try:
            app_ctx.secrets = SecretStore()
            monkeypatch.setattr(dev, "_read_login", lambda *_: login)
            dev.attach(app_ctx, call=controller, read=input)
            assert json.loads(store.get(dev.LOGIN)) == login
            app_ctx.secrets = SecretStore()
            monkeypatch.setattr(dev, "_read_login", lambda *_: pytest.fail("should reuse login"))
            dev.attach(app_ctx, call=controller, read=input)
            assert requests == ["subscriptions/", "attach/"] * 2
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
