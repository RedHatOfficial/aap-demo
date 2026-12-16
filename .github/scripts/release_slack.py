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
import re
import sys
import urllib.request

MAX_BODY_CHARS = 2400
# Broad @word matcher: trim_body uses it to keep "@"-prefixed words out
# of Slack's mention detection. Deliberately unanchored.
HANDLE_RE = re.compile(r"@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}[A-Za-z0-9])?)")
# GitHub's generated notes credit authors as "... by @handle in <url>".
# Anchoring here keeps decorator/email "@word" fragments in PR titles
# out of the Contributors line.
CONTRIBUTOR_RE = re.compile(r"by @([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}[A-Za-z0-9])?)")


def env(name: str, required: bool = True) -> str:
    value = os.environ.get(name, "").strip()
    if not value and required:
        print(f"::error::{name} is not set")
        sys.exit(1)
    return value


def trim_body(body: str) -> str:
    """Reduce GitHub release notes to plain lines for a Slack code block.

    The changelog renders inside a ``` block, so no mrkdwn formatting is
    applied: sections keep their plain names and links stay as text.
    """
    lines: list[str] = []
    total = 0
    for line in body.splitlines():
        # GitHub notes use "## Section" and "* #PR: title" shapes. Promote
        # section headings to plain lines and drop the "What's Changed"
        # heading the header block replaces.
        stripped = line.strip()
        if stripped.startswith("## "):
            stripped = stripped[3:].strip()
            # The headline already says what released; drop the
            # redundant "What's Changed" section heading.
            if stripped == "What's Changed":
                continue
        if not stripped:
            if lines and lines[-1]:
                lines.append("")
                total += 1
            continue
        if total + len(stripped) > MAX_BODY_CHARS:
            lines.append(f"... {len(body)} characters in the full notes - see the release.")
            break
        # Strip the "@" from GitHub handles: Slack resolves "@handle"
        # into member mentions (display names) even inside code blocks.
        # The contributors line below carries the handles instead.
        stripped = HANDLE_RE.sub(lambda m: m.group(1), stripped)
        # Break up runs of three or more backticks so the notes cannot
        # close the code fence and inject mrkdwn (zero-width space,
        # invisible in Slack). Every backtick in the run is broken, not
        # just the first three, or a 4+ run would leave a closing fence.
        stripped = re.sub(r"`{3,}", lambda m: "`\u200b" * len(m.group(0)), stripped)
        lines.append(stripped)
        total += len(stripped)
    return "\n".join(lines).strip()


def contributor_links(body: str) -> list[str]:
    """Return unique GitHub profile links for every @handle in the notes.

    Order of first appearance, deduplicated. Inside the code block the
    handles stay plain text; this line makes each one a clickable
    https://github.com/<handle> link instead of a Slack mention.
    """
    seen: list[str] = []
    for match in CONTRIBUTOR_RE.finditer(body):
        handle = match.group(1)
        if handle.lower() not in [h.lower() for h in seen]:
            seen.append(handle)
    return [f"<https://github.com/{handle}|@{handle}>" for handle in seen]


def main() -> None:
    token = env("SLACK_BOT_TOKEN")
    channel = env("SLACK_CHANNEL")
    tag = env("RELEASE_TAG")
    # The tag lands in mrkdwn surfaces (code chip, link label, PyPI
    # URL), so reject anything that could break out of them.
    if not re.fullmatch(r"v?[A-Za-z0-9][A-Za-z0-9._+-]*", tag):
        print(f"::error::RELEASE_TAG is not a valid release tag: {tag!r}")
        sys.exit(1)
    url = env("RELEASE_URL")
    body = env("RELEASE_BODY", required=False)
    repo = env("REPO_NAME", required=False) or "aap-demo"

    notes = trim_body(body)
    contributors = contributor_links(body)
    pypi_url = f"https://pypi.org/project/aap-demo/{tag.lstrip('v')}/"

    # Plain-text fallback for screen readers, notification previews, and
    # clients that cannot render blocks: the same content as the blocks.
    fallback = (
        f"aap-demo {tag} is released!\n\n{notes}\n\n"
        if notes
        else f"aap-demo {tag} is released!\n\n"
    )
    fallback += f"To upgrade:\naap-demo update\npipx upgrade aap-demo\n\n{url} | {pypi_url}"

    payload = {
        "channel": channel,
        "username": "aap-demo",
        "icon_emoji": ":ansible-product-icon:",
        # Keep the message compact: never unfurl links or media into
        # previews, in DMs or channels alike. link_names=0 stops Slack
        # from resolving "@handle" text (e.g. the contributor link
        # labels) into real mentions.
        "unfurl_links": False,
        "unfurl_media": False,
        "link_names": False,
        "text": fallback,
        "blocks": [
            # Header block for the big rendering. The sender name already
            # shows "aap-demo" directly above this line, so the headline
            # leads with "Release" instead to avoid doubling it. Header
            # blocks are plain text, so no inline-code chip here.
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"Release {tag} is now available!",
                },
            },
            # Changelog first, in one code block — same shape as the
            # carbonite announce message (headline, code block, links).
            # Handles stay plain text in here so Slack cannot resolve
            # them into mentions; the contributors line below links
            # them to their GitHub profiles instead.
            *(
                [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"```{notes}```",
                        },
                    }
                ]
                if notes
                else []
            ),
            *(
                [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": "*Contributors:* " + " · ".join(contributors),
                        },
                    }
                ]
                if contributors
                else []
            ),
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": ("*To upgrade:*\n```aap-demo update```\n```pipx upgrade aap-demo```"),
                },
            },
            # One link line at the bottom, carbonite-style; unfurling is
            # disabled above so it stays a single compact line.
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f":ansible-product-icon: *<{url}|aap-demo {tag}>* — "
                        f"<https://pypi.org/project/aap-demo/{tag.lstrip('v')}/|PyPI>"
                    ),
                },
            },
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
