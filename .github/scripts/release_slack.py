"""Post a release announcement to Slack when a GitHub release publishes.

Reads the release tag, URL, and body from the environment (provided by
release-notify.yaml), renders a Slack message, and posts it with the bot
token via chat.postMessage. The message shows up as "aap-demo" with the
ansible-product-icon avatar.

Exits non-zero on any failure so the workflow run is visibly red; a
missing token or channel fails before anything is sent.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

MAX_BODY_CHARS = 2400


def env(name: str, required: bool = True) -> str | None:
    value = os.environ.get(name, "").strip()
    if not value and required:
        print(f"::error::{name} is not set")
        sys.exit(1)
    return value


def trim_body(body: str) -> str:
    """Reduce GitHub release notes to text Slack can render in one block."""
    lines: list[str] = []
    total = 0
    for line in body.splitlines():
        # GitHub notes use "## Section" and "* #PR: title" shapes. Slack
        # mrkdwn has no headers, so promote sections to bold lines and
        # drop the "What's Changed" heading the header block replaces.
        stripped = line.strip()
        if stripped.startswith("## "):
            stripped = f"*{stripped[3:].strip()}*"
        if not stripped:
            if lines and lines[-1]:
                lines.append("")
                total += 1
            continue
        if total + len(stripped) > MAX_BODY_CHARS:
            lines.append(f"_… {len(body)} characters in the full notes — see the release._")
            break
        lines.append(stripped)
        total += len(stripped)
    return "\n".join(lines).strip()


def main() -> None:
    token = env("SLACK_BOT_TOKEN")
    channel = env("SLACK_CHANNEL")
    tag = env("RELEASE_TAG")
    url = env("RELEASE_URL")
    body = env("RELEASE_BODY", required=False) or ""
    repo = env("REPO_NAME", required=False) or "aap-demo"

    payload = {
        "channel": channel,
        "username": "aap-demo",
        "icon_emoji": ":ansible-product-icon:",
        "text": f"aap-demo {tag} is out — {url}",
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"aap-demo {tag} is out",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*To upgrade:*\n"
                        f"```aap-demo update```\n"
                        f"```pipx upgrade aap-demo```\n\n"
                        f"<{url}|Release notes> | "
                        f"<https://pypi.org/project/aap-demo/{tag.lstrip('v')}/|PyPI>"
                    ),
                },
            },
            *(
                [
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": trim_body(body)},
                    }
                ]
                if trim_body(body)
                else []
            ),
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Posted automatically from the {repo} release workflow.",
                    }
                ],
            },
        ],
    }

    request = urllib.request.Request(
        "https://slack.com/api/chat.postMessage",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode())

    if not result.get("ok"):
        print(f"::error::Slack rejected the post: {result.get('error', 'unknown error')}")
        sys.exit(1)

    message_ts = result.get("ts", "?")
    print(f"Posted aap-demo {tag} to {channel} (ts={message_ts})")


if __name__ == "__main__":
    main()
