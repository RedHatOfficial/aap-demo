"""AppContext — everything a core operation needs, and nothing from ``cli/``.

Every seam the test suite substitutes hangs off this object: the runner, the
console, the secret store, and the event emitter. ``cluster/``, ``addons/``,
``gui/``, and ``desktop/`` all receive one of these; none of them import
``cli/``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from aap_demo.core.config import Config
from aap_demo.core.console import Console
from aap_demo.core.events import EventEmitter
from aap_demo.core.paths import Paths, kubeconfig_env_value
from aap_demo.core.secrets import SecretStore


@dataclass
class AppContext:
    config: Config
    paths: Paths
    console: Console
    runner: Any
    secrets: SecretStore
    events: EventEmitter = field(default_factory=EventEmitter)
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))

    #: CLI-shaped state that is not a persisted setting.
    output: str = "rich"
    force: bool = False
    assume_yes: bool = False
    verbose: bool = False
    kubeconfig_override: Optional[Path] = None
    kube_context: Optional[str] = None

    #: Preserves bash's ``_NAMESPACE_EXPLICIT`` — ``test``
    #: behaves differently when the namespace was set explicitly vs. defaulted.
    namespace_explicit: bool = False

    #: A flag or environment variable set the VM size, so ``create`` does not ask.
    vm_size_explicit: bool = False

    @property
    def namespace(self) -> str:
        return self.config.get("core.namespace", "aap-operator")

    @property
    def quiet(self) -> bool:
        return bool(self.config.get("core.quiet", False)) or self.console.quiet

    @property
    def kubeconfig_files(self) -> Tuple[Path, ...]:
        """Ordered inputs to client-go. Explicit aap-demo overrides name one file."""
        if self.kubeconfig_override is not None:
            return (self.kubeconfig_override,)
        explicit = self.env.get("AAP_DEMO_KUBECONFIG")
        if explicit:
            return (Path(explicit),)
        return self._ambient_kubeconfig_files() or (self.paths.kubeconfig,)

    def _ambient_kubeconfig_files(self) -> Tuple[Path, ...]:
        value = self.env.get("KUBECONFIG", "")
        if os.name == "nt":
            # Go's filepath.SplitList allows semicolons inside double quotes.
            entries = [entry.replace('"', "") for entry in re.findall(r'(?:[^;"]|"[^"]*")+', value)]
        else:
            entries = value.split(os.pathsep)
        return tuple(dict.fromkeys(Path(entry) for entry in entries if entry))

    @property
    def kubeconfig(self) -> Path:
        """Write the local context to the highest-precedence file."""
        return self.kubeconfig_files[0]

    def kube_env(self) -> Dict[str, str]:
        env = dict(self.env)
        if (
            self.kubeconfig_override is not None
            or env.get("AAP_DEMO_KUBECONFIG")
            or not self._ambient_kubeconfig_files()
        ):
            env["KUBECONFIG"] = kubeconfig_env_value(self.kubeconfig)
        return env
