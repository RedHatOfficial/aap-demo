import base64

import pytest

from aap_demo.addons.ao.api import Http, Response
from aap_demo.addons.product_demos_api import ProductDemosClient
from aap_demo.core.errors import AddonError


class FakeHttp(Http):
    def __init__(self, responses):
        super().__init__(context=None)
        self.responses = responses
        self.calls = []

    def call(self, method, url, *, body=None, headers=None):
        self.calls.append((method, url, body, headers))
        return self.responses.pop(0)


def test_call_uses_basic_auth_and_json_body():
    http = FakeHttp([Response(200, {"id": 1})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    assert client.call("controller", "POST", "/projects/", {"name": "demo"}).body == {"id": 1}
    method, url, body, headers = http.calls[0]
    assert (method, url, body) == (
        "POST",
        "https://aap.example.test/api/controller/v2/projects/",
        {"name": "demo"},
    )
    assert headers == {
        "Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()
    }


def test_list_all_follows_same_origin_pages_and_find_matches_exact_values():
    http = FakeHttp(
        [
            Response(
                200,
                {
                    "results": [{"name": "Demo", "organization": "Other"}],
                    "next": "https://aap.example.test/api/controller/v2/projects/?page=2",
                },
            ),
            Response(
                200,
                {
                    "results": [
                        {"name": "Demo extra", "organization": "Org"},
                        {"name": "Demo", "organization": "Org"},
                    ],
                    "next": None,
                },
            ),
        ]
    )
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    assert client.find("controller", "/projects/", name="Demo", organization="Org") == {
        "name": "Demo",
        "organization": "Org",
    }
    assert len(http.calls) == 2


def test_list_all_refuses_cross_host_next_link():
    http = FakeHttp([Response(200, {"results": [], "next": "https://other.example.test/leak"})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError, match="pagination link"):
        client.list_all("controller", "/projects/")

    assert len(http.calls) == 1


def test_call_error_includes_status_and_endpoint_but_not_body():
    http = FakeHttp([Response(500, {"detail": "test-secret"})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError) as exc:
        client.call("gateway", "GET", "/users/")

    assert "HTTP 500" in str(exc.value)
    assert "/users/" in str(exc.value)
    assert "test-secret" not in str(exc.value)
