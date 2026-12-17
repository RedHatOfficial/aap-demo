import base64
import io
import json
import urllib.error

import pytest

from aap_demo.addons import product_demos_api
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
    assert headers == {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}


def test_attach_credential_skips_an_existing_association():
    http = FakeHttp([Response(200, {"results": [{"id": 17}, {"id": 18}]})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    client.attach_credential(50, 18)

    assert [(method, url, body) for method, url, body, _ in http.calls] == [
        ("GET", "https://aap.example.test/api/controller/v2/job_templates/50/credentials/", None)
    ]


def test_attach_credential_posts_when_the_association_is_missing():
    http = FakeHttp([Response(200, {"results": [{"id": 17}]}), Response(201, {})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    client.attach_credential(50, 18)

    assert [(method, url, body) for method, url, body, _ in http.calls] == [
        ("GET", "https://aap.example.test/api/controller/v2/job_templates/50/credentials/", None),
        (
            "POST",
            "https://aap.example.test/api/controller/v2/job_templates/50/credentials/",
            {"id": 18},
        ),
    ]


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


@pytest.mark.parametrize(
    "body",
    [
        ["private body"],
        {"raw": "<html>private body</html>"},
        {"results": "private body"},
        {"resources": [{"id": 2}, "private body"]},
    ],
)
def test_list_all_rejects_malformed_second_page_without_exposing_contents(body):
    http = FakeHttp(
        [
            Response(200, {"results": [{"id": 1}], "next": "/secret-link/"}),
            Response(200, body),
        ]
    )
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError) as exc:
        client.list_all("controller", "/projects/")

    assert len(http.calls) == 2
    assert "/api/controller/v2/projects/" in str(exc.value)
    assert "HTTP 200" in str(exc.value)
    assert "private body" not in str(exc.value)
    assert "secret-link" not in str(exc.value)


def test_list_all_accepts_empty_resources():
    http = FakeHttp([Response(200, {"resources": []})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    assert client.list_all("gateway", "/users/") == []


@pytest.mark.parametrize("link", [False, 0, [], {}, 1, {"private": "secret"}])
def test_list_all_rejects_non_string_next_without_requesting_it(link):
    http = FakeHttp([Response(200, {"results": [], "next": link})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError, match="pagination link") as error:
        client.list_all("controller", "/projects/")

    assert "secret" not in str(error.value)
    assert len(http.calls) == 1


def test_list_all_refuses_cross_host_next_link():
    http = FakeHttp([Response(200, {"results": [], "next": "https://other.example.test/leak"})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError, match="pagination link"):
        client.list_all("controller", "/projects/")

    assert len(http.calls) == 1


def test_list_all_error_omits_secret_in_same_origin_next_path():
    sentinel = "test-secret-token"
    http = FakeHttp(
        [
            Response(
                200,
                {"results": [], "next": f"https://aap.example.test/api/controller/v2/{sentinel}/"},
            ),
            Response(500, {"detail": "private error"}),
        ]
    )
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError) as exc:
        client.list_all("controller", "/projects/")

    assert "/api/controller/v2/projects/" in str(exc.value)
    assert "HTTP 500" in str(exc.value)
    assert sentinel not in str(exc.value)
    assert "private error" not in str(exc.value)


def test_list_all_redacts_transport_errors_on_follow_up_requests():
    sentinel = "transport-secret-sentinel"
    link = f"https://aap.example.test/api/controller/v2/{sentinel}/"
    urls = []

    def opener(request, **kwargs):
        urls.append(request.full_url)
        if len(urls) == 1:
            response = io.BytesIO(json.dumps({"results": [], "next": link}).encode())
            response.status = 200
            return response
        raise urllib.error.URLError(f"cannot fetch {request.full_url}")

    http = Http(context=None, opener=opener)
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError) as exc:
        client.list_all("controller", "/projects/")

    assert urls == ["https://aap.example.test/api/controller/v2/projects/", link]
    assert exc.value.hint is None
    assert "/api/controller/v2/projects/" in str(exc.value)
    assert sentinel not in str(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None


def test_list_all_redacts_malformed_next_link_errors():
    sentinel = "ipv6-secret-sentinel"
    link = f"https://[{sentinel}/path"
    http = FakeHttp([Response(200, {"results": [], "next": link})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError, match="pagination link is invalid") as exc:
        client.list_all("controller", "/projects/")

    assert "/api/controller/v2/projects/" in str(exc.value)
    assert sentinel not in str(exc.value)
    assert link not in str(exc.value)
    assert len(http.calls) == 1


def test_call_error_includes_status_and_endpoint_but_not_body():
    http = FakeHttp([Response(500, {"detail": "test-secret"})])
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError) as exc:
        client.call("gateway", "GET", "/users/")

    assert "HTTP 500" in str(exc.value)
    assert "/users/" in str(exc.value)
    assert "test-secret" not in str(exc.value)


def test_client_for_context_loads_route_password_and_tls(app_ctx, monkeypatch):
    from aap_demo.addons.common import gateway
    from aap_demo.cluster import aap

    monkeypatch.setattr(gateway, "aap_namespace", lambda _ctx: "demo-ns")
    monkeypatch.setattr(
        gateway, "gateway_url", lambda _ctx, *, namespace: f"https://{namespace}.example.test"
    )
    monkeypatch.setattr(aap, "admin_password", lambda _ctx, ns: f"password-{ns}")
    monkeypatch.setattr(product_demos_api, "tls_context", lambda _ctx: "tls")
    monkeypatch.setattr(product_demos_api, "Http", lambda context: ("http", context))

    client = product_demos_api.client_for_context(app_ctx)

    assert (client.route, client.username, client.password) == (
        "demo-ns.example.test",
        "admin",
        "password-demo-ns",
    )
    assert client.http == ("http", "tls")


def test_client_for_context_stops_before_loading_password_when_gateway_is_missing(
    app_ctx, fake_runner, monkeypatch
):
    http = FakeHttp([])
    monkeypatch.setattr(product_demos_api, "Http", lambda _context: http)
    fake_runner.ok("kubectl get aap -n aap-operator -o json", '{"items":[]}')
    fake_runner.ok("kubectl get deploy -n aap-operator -o json", '{"items":[]}')
    fake_runner.fail("kubectl get route aap -n aap-operator")
    fake_runner.ok("kubectl get route -n aap-operator", "unrelated.example.test")

    with pytest.raises(AddonError, match="gateway deployment not found"):
        product_demos_api.client_for_context(app_ctx)

    assert fake_runner.commands == [
        "kubectl get aap -n aap-operator -o json",
        "kubectl get deploy -n aap-operator -o json",
    ]
    assert not http.calls


def test_list_all_errors_if_page_limit_is_reached_with_more_results(monkeypatch):
    monkeypatch.setattr(product_demos_api, "MAX_PAGES", 2)
    http = FakeHttp(
        [
            Response(200, {"results": [{"id": 1}], "next": "?page=2"}),
            Response(200, {"results": [{"id": 2}], "next": "?page=3-secret"}),
        ]
    )
    client = ProductDemosClient(http, "aap.example.test", "admin", "pw")

    with pytest.raises(AddonError, match="pagination exceeded the page limit") as exc:
        client.list_all("controller", "/projects/")

    assert "page=3-secret" not in str(exc.value)
    assert len(http.calls) == 2
