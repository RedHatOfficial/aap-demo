"""Authenticate the opaque Controller artifact before accepting any publication fields."""

import ast
import base64
import hashlib
import hmac
import json

from ansible.errors import AnsibleFilterError


def _mac(key, encoded):
    if not isinstance(key, str) or not key:
        raise AnsibleFilterError("Missing review signing credential")
    return hmac.new(key.encode(), encoded.encode("ascii"), hashlib.sha256).hexdigest()


def seal_review(payload, key):
    data = json.dumps(payload, ensure_ascii=True, sort_keys=True).encode()
    encoded = base64.urlsafe_b64encode(data).decode()
    return _mac(key, encoded) + "." + encoded


def open_review(value, key):
    if isinstance(value, str) and value.isascii():
        signature, _, encoded = value.partition(".")
        if encoded and hmac.compare_digest(signature, _mac(key, encoded)):
            return json.loads(base64.urlsafe_b64decode(encoded))
    raise AnsibleFilterError("Invalid review artifact signature")


def review_trigger(value):
    """AO stringifies embedded objects with Python repr. Direct callers can use JSON."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and len(value) <= 131072:
        try:
            event = ast.literal_eval(value[3:]) if value.startswith("pr:{") else json.loads(value)
            if isinstance(event, dict):
                return event
        except (ValueError, SyntaxError, RecursionError):
            pass
    raise AnsibleFilterError("Expected a PR trigger object")


class FilterModule:
    def filters(self):
        return {
            "seal_review": seal_review,
            "open_review": open_review,
            "review_trigger": review_trigger,
        }
