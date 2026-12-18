"""Controller counts inventory aliases as automated hosts, even for local connections."""

from pathlib import Path

import yaml

PLAYBOOKS = Path(__file__).resolve().parents[2] / "addons/ao/playbooks"


def test_sync_reuses_localhost_and_isolates_exports() -> None:
    (play,) = yaml.safe_load((PLAYBOOKS / "sync-ao-demos.yml").read_text(encoding="utf-8"))
    assert play["hosts"] == "localhost"
    assert play["connection"] == "local"
    block = play["tasks"][0]
    (sync,) = block["block"]
    assert sync["loop"] == "{{ __ao_sources }}"
    assert sync["loop_control"]["loop_var"] == "__ao_source"
    assert block["always"][0]["ansible.builtin.file"]["state"] == "absent"

    tasks = yaml.safe_load((PLAYBOOKS / sync["ansible.builtin.include_tasks"]).read_text())
    facts = [task.get("ansible.builtin.set_fact", {}) for task in tasks]
    for key in ("__ao_triggers", "__ao_nodes"):
        assert next(fact[key] for fact in facts if key in fact) == []
