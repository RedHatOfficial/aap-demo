"""``cli/observe.py``: the ``status`` and ``diagnose`` command bodies."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from aap_demo.cli import observe
from aap_demo.core.context import AppContext
from aap_demo.core.version import VersionInfo
from aap_demo.exec.runner import FakeRunner


@pytest.fixture(autouse=True)
def _stub_version(monkeypatch: pytest.MonkeyPatch) -> None:
    from aap_demo.cluster import status as status_mod

    fake_version = VersionInfo(
        version="1.2.3",
        source="/src",
        install_mode="checkout",
        git_sha="abc1234",
    )
    monkeypatch.setattr(status_mod.version_mod, "version_info", lambda runner: fake_version)
    monkeypatch.setattr(status_mod.version_mod, "remote_url", lambda runner: "unknown")


def _ns(**kwargs) -> argparse.Namespace:
    return argparse.Namespace(**kwargs)


# -- status -------------------------------------------------------------


def test_status_text_output_reports_not_created(
    app_ctx: AppContext, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    app_ctx.env["HOME"] = str(tmp_path)
    fake_runner.fail("crc status -o json")
    rc = observe.status(app_ctx, _ns())
    assert rc == 0
    # Report body is stdout whatever the severity — bash printed all of it
    # there, and splitting it across streams loses the ordering between the
    # state line and its "Start with" hint. Bash's cluster line also carries
    # no ✓/⚠/✗ glyph, just a colored word.
    assert "Cluster:     not running" in app_ctx.console.stdout
    assert "aap-demo create" in app_ctx.console.stdout
    assert app_ctx.console.stderr == ""


def test_status_json_output_is_well_formed(
    app_ctx: AppContext, fake_runner: FakeRunner, tmp_path: Path
) -> None:
    app_ctx.env["HOME"] = str(tmp_path)
    fake_runner.fail("crc status -o json")
    app_ctx.output = "json"
    rc = observe.status(app_ctx, _ns())
    assert rc == 0
    payload = json.loads(app_ctx.console.stdout)
    assert payload["cluster_state"] == "not_created"
    assert payload["tool_version"] == "1.2.3 (abc1234)"


# -- diagnose -------------------------------------------------------------


def _healthy_host(**overrides):
    from aap_demo.diagnostics.crc_host import HostProbe

    values = dict(
        system="Darwin",
        which_crc=lambda: "/usr/local/bin/crc",
        crc_version=lambda: "CRC version: 2.64.0\n",
        status=lambda: {"crcStatus": "Running"},
        machine_exists=lambda: True,
        daemons=lambda: ["/usr/local/bin/crc daemon --log-level debug"],
        port_open=lambda host, port: True,
        resolve=lambda path: path,
    )
    values.update(overrides)
    return HostProbe(**values)


@pytest.fixture(autouse=True)
def _stub_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from aap_demo.diagnostics import crc_host

    stub = classmethod(lambda cls, runner, home: _healthy_host())
    monkeypatch.setattr(crc_host.HostProbe, "live", stub)


@pytest.fixture(autouse=True)
def _stub_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk section must never measure the developer's real ~/.crc."""
    from aap_demo.diagnostics import crc_disk
    from aap_demo.infra import crc_disk as infra_disk

    absent = crc_disk.DiskProbe(
        home=Path("/nowhere"),
        usage=lambda: infra_disk.DirUsage(crc_dir=Path("/nowhere/.crc"), exists=False),
        free_bytes=lambda: None,
        in_use=lambda: set(),
        dir_limit_bytes=0,
        min_free_bytes=0,
    )
    monkeypatch.setattr(crc_disk.DiskProbe, "live", classmethod(lambda cls, ctx: absent))


def test_diagnose_names_a_hung_crc_instead_of_a_missing_cluster(
    app_ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aap_demo.diagnostics import crc_host

    hung = _healthy_host(status=lambda: {}, daemons=lambda: [], port_open=lambda h, p: False)
    monkeypatch.setattr(crc_host.HostProbe, "live", classmethod(lambda cls, runner, home: hung))
    fake_runner.fail("crc status -o json")
    fake_runner.fail("kubectl cluster-info")

    rc = observe.diagnose(app_ctx, _ns())

    out = app_ctx.console.stdout
    assert rc == 1
    assert "a 'crc start' may be hung" in out
    assert "crc daemon is not running" in out
    assert "127.0.0.1:2222" in out
    assert "run 'crc setup'" in out
    assert "OpenShift Local is not responding" in out
    assert "cluster not found" not in out


def test_diagnose_names_unknown_crc_with_a_vm_instead_of_a_missing_cluster(
    app_ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aap_demo.diagnostics import crc_host

    unknown = _healthy_host(status=lambda: {"crcStatus": "Unknown"}, port_open=lambda h, p: False)
    monkeypatch.setattr(crc_host.HostProbe, "live", classmethod(lambda cls, runner, home: unknown))
    fake_runner.fail("crc status -o json")
    fake_runner.fail("kubectl cluster-info")

    rc = observe.diagnose(app_ctx, _ns())

    out = app_ctx.console.stdout
    assert rc == 1
    assert "OpenShift Local is not responding" in out
    assert "127.0.0.1:2222" in out
    assert "cluster not found" not in out


def test_diagnose_returns_1_when_cluster_unreachable(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.fail("crc status -o json")
    fake_runner.fail("kubectl cluster-info")
    rc = observe.diagnose(app_ctx, _ns())
    assert rc == 1
    assert "Cannot proceed without cluster connectivity" in app_ctx.console.stdout


def test_diagnose_returns_0_when_fully_healthy(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.ok(
        "crc status -o json", stdout='{"crcStatus": "Running", "diskUse": 1, "diskSize": 100}'
    )
    fake_runner.ok("kubectl cluster-info", stdout="ok")
    fake_runner.fail(["kubectl", "get", "sc", "topolvm-provisioner"])
    fake_runner.fail(["kubectl", "get", "sc", "nfs-local-rwx"])
    fake_runner.fail(["kubectl", "get", "namespace", app_ctx.namespace])
    fake_runner.ok(["kubectl", "get", "clusterrolebinding", "-o", "wide"], stdout="")
    fake_runner.ok(
        [
            "kubectl",
            "get",
            "aap",
            "-n",
            app_ctx.namespace,
            "-o",
            "jsonpath={.items[0].metadata.name}",
        ],
        stdout="",
    )
    fake_runner.ok(["kubectl", "get", "pods", "-n", "openshift-dns", "--no-headers"], stdout="")

    rc = observe.diagnose(app_ctx, _ns())

    # Missing storage classes and no namespace are warnings/info, not
    # failures, on a cluster that has never been deployed to.
    assert rc == 0


def test_diagnose_returns_0_when_issues_exist_but_the_cluster_is_reachable(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    """Bash exits 1 only on lost connectivity; aap-demo keeps
    0/1/2 exactly as bash used them, so found issues still exit 0."""
    fake_runner.ok(
        "crc status -o json", stdout='{"crcStatus": "Running", "diskUse": 99, "diskSize": 100}'
    )
    fake_runner.ok("kubectl cluster-info", stdout="ok")
    fake_runner.fail(["kubectl", "get", "sc", "topolvm-provisioner"])
    fake_runner.fail(["kubectl", "get", "sc", "nfs-local-rwx"])
    fake_runner.fail(["kubectl", "get", "namespace", app_ctx.namespace])
    fake_runner.ok(["kubectl", "get", "clusterrolebinding", "-o", "wide"], stdout="")
    fake_runner.ok(
        [
            "kubectl",
            "get",
            "aap",
            "-n",
            app_ctx.namespace,
            "-o",
            "jsonpath={.items[0].metadata.name}",
        ],
        stdout="",
    )
    fake_runner.ok(["kubectl", "get", "pods", "-n", "openshift-dns", "--no-headers"], stdout="")

    rc = observe.diagnose(app_ctx, _ns())

    assert rc == 0
    # Every report line — checks and summary — is stdout, and each check line
    # is indented two spaces under its section header, as bash printed them.
    assert "issue(s)" in app_ctx.console.stdout
    assert app_ctx.console.stderr == ""
    assert "  [x] Disk usage: 99% — critically low space" in app_ctx.console.stdout_lines
    assert "Storage:" in app_ctx.console.stdout_lines


def test_diagnose_ai_embedded_after_healthy_report(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.ok(
        "crc status -o json", stdout='{"crcStatus": "Running", "diskUse": 1, "diskSize": 100}'
    )
    fake_runner.ok("kubectl cluster-info", stdout="ok")
    fake_runner.fail(["kubectl", "get", "sc", "topolvm-provisioner"])
    fake_runner.fail(["kubectl", "get", "sc", "nfs-local-rwx"])
    fake_runner.fail(["kubectl", "get", "namespace", app_ctx.namespace])
    fake_runner.ok(["kubectl", "get", "clusterrolebinding", "-o", "wide"], stdout="")
    fake_runner.ok(
        [
            "kubectl",
            "get",
            "aap",
            "-n",
            app_ctx.namespace,
            "-o",
            "jsonpath={.items[0].metadata.name}",
        ],
        stdout="",
    )
    fake_runner.ok(["kubectl", "get", "pods", "-n", "openshift-dns", "--no-headers"], stdout="")
    fake_runner.ok(
        f"kubectl get pods -n {app_ctx.namespace} -o wide --no-headers", stdout="No pods"
    )
    fake_runner.ok(f"kubectl get pvc -n {app_ctx.namespace}", stdout="No PVCs")
    fake_runner.ok("kubectl get sc", stdout="No storage classes")
    fake_runner.ok(f"kubectl get aap -n {app_ctx.namespace} -o yaml", stdout="No AAP CR")
    fake_runner.ok(
        f"kubectl get events -n {app_ctx.namespace} --sort-by=.lastTimestamp",
        stdout="No events",
    )
    app_ctx.env = {"CURSOR_AGENT": "1"}

    rc = observe.diagnose(app_ctx, _ns(ai=True))

    assert rc == 0
    assert "AI Analysis (Cursor Agent)" in app_ctx.console.stdout
    saved = app_ctx.paths.state_dir / "diagnose-ai-context.txt"
    assert saved.is_file()


def test_diagnose_json_output(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.fail("crc status -o json")
    fake_runner.fail("kubectl cluster-info")
    app_ctx.output = "json"

    rc = observe.diagnose(app_ctx, _ns())

    assert rc == 1
    payload = json.loads(app_ctx.console.stdout)
    assert payload["cluster_reachable"] is False
