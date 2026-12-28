"""Provider generation and transition contracts; no controller integration.

A host must hold its own sender lock through admission, guard, send and settlement.
Offline review and a bound route are not production authorization.
"""
import hashlib
import ipaddress
import re
import urllib.parse
from pathlib import PurePosixPath

import notification_adapters as adapters
import notification_gotify as gotify
from notification_provider import require_acceptance, validate_presentation

CONFIG_SCHEMA = "quietmesh.notification.route.v1"
PLAN_SCHEMA = "quietmesh.notification.route-transition.v1"
MAX_GENERATION = 2**31 - 1
MAX_REVIEW_AGE = 300
KINDS = ("gotify", "webhook", "ntfy", "local_log")


class RouteHold(ValueError):
    """Redacted configuration, generation or transition hold."""


def require(condition):
    if not condition:
        raise RouteHold("notification route held")


def digest(value):
    return hashlib.sha256(adapters.encode(value)).hexdigest()


def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", value))
    return value


def gotify_origin(value):
    require(isinstance(value, str) and 0 < len(value) <= 2048)
    if value.startswith("https://"):
        return adapters.https_endpoint(value, root=True)
    # Existing controller-local HTTP exception. No route lookup in review;
    # the existing Gotify worker must independently establish local routing.
    try:
        parsed = urllib.parse.urlsplit(value)
        address = ipaddress.IPv4Address(parsed.hostname)
        require(value in (f"http://{address}:8080", f"http://{address}:8080/"))
    except (ValueError, TypeError):
        raise RouteHold("notification route held") from None
    return f"http://{address}:8080/"


def validate_config(value):
    """Return a normalized copy; no environment, credential or filesystem reads."""
    try:
        require(isinstance(value, dict) and set(value) == {
            "schema", "generation", "provider", "destination", "credential"})
        require(value["schema"] == CONFIG_SCHEMA and type(value["generation"]) is int
                and 1 <= value["generation"] <= MAX_GENERATION and value["provider"] in KINDS)
        kind = value["provider"]
        destination = value["destination"]
        credential = value["credential"]
        require(isinstance(destination, dict))
        if kind == "local_log":
            require(set(destination) == {"directory"} and credential is None)
            path = destination["directory"]
            require(isinstance(path, str) and 1 <= len(path) <= 1024
                    and all(32 <= ord(c) <= 126 for c in path) and "\\" not in path)
            parsed = PurePosixPath(path)
            require(parsed.is_absolute() and len(parsed.parts) > 1 and ".." not in parsed.parts
                    and str(parsed) == path and not path.startswith("//"))
            normalized = {"directory": path}
        else:
            require(isinstance(credential, dict) and set(credential) == {"ref", "revision"})
            credential = {"ref": identifier(credential["ref"]), "revision": identifier(credential["revision"])}
            require(set(destination) == ({"url", "topic"} if kind == "ntfy" else {"url"}))
            endpoint = (gotify_origin(destination["url"]) if kind == "gotify"
                        else adapters.https_endpoint(destination["url"], root=kind == "ntfy"))
            normalized = {"url": endpoint}
            if kind == "ntfy":
                normalized["topic"] = adapters.topic_value(destination["topic"])
        return {"schema": CONFIG_SCHEMA, "generation": value["generation"], "provider": kind,
                "destination": normalized, "credential": credential}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise RouteHold("notification route held") from None


def route_identity(config):
    normalized = validate_config(config)
    return {"generation": normalized["generation"], "provider": normalized["provider"],
            "configuration_sha256": digest(normalized)}


def destination_identity(config):
    normalized = validate_config(config)
    normalized.pop("generation")
    return digest(normalized)


class BoundRoute:
    """Exactly one bounded adapter, tied to a caller-owned generation guard.

    The guard must obtain the currently authorized config digest under the
    same external sender lock that covers dispatch and final settlement.
    No persisted config switch, fallback, retry, credential cache or legacy
    payload translation is implemented here.
    """
    def __init__(self, config, approved_sha256, guard, resolve_credential):
        self._config = validate_config(config)
        self._sha = digest(self._config)
        require(is_digest(approved_sha256) and approved_sha256 == self._sha
                and callable(guard) and callable(resolve_credential))
        self._guard = guard
        self._resolve = resolve_credential

    def _check(self):
        try:
            require(self._guard() == self._sha)
        except Exception:  # noqa: BLE001 - host callback may carry private data
            raise RouteHold("notification route generation changed or unavailable") from None

    def _provider(self):
        self._check()
        kind = self._config["provider"]
        destination = self._config["destination"]
        try:
            if kind == "local_log":
                provider = adapters.LocalLogProvider(destination["directory"])
            else:
                entry = self._config["credential"]
                token = self._resolve(entry["ref"], entry["revision"])
                if kind == "gotify":
                    provider = gotify.BoundedGotifyProvider(destination["url"], token)
                else:
                    provider = adapters.HTTPSProvider(kind, destination["url"], token,
                                                      topic=destination.get("topic"))
        except Exception:  # noqa: BLE001 - never disclose resolver errors or private endpoint
            raise RouteHold("notification route credential or destination unavailable") from None
        self._check()
        return provider

    def preflight(self):
        """Validate the selected credential and adapter without network I/O."""
        self._provider()

    def send(self, presentation):
        validate_presentation(presentation)
        provider = self._provider()
        # All adapters are bounded. Do not catch and retry ambiguous acceptance.
        require_acceptance(provider.send(presentation))


def _timestamp(value):
    require(type(value) is int and 0 <= value <= 253402300799)
    return value


def transition_plan(current, target, status, captured_at, reviewed_at, *,
                    intent="switch", prior_config=None):
    """Pure offline proposal, exact redacted diagnostic and generation binding."""
    # Deferred import keeps the portable CLI and routing library independent.
    from notification_portable import cutover_review

    current = validate_config(current)
    target = validate_config(target)
    require(target["generation"] == current["generation"] + 1)
    require(intent in ("switch", "rollback"))
    require(destination_identity(current) != destination_identity(target))
    if intent == "rollback":
        prior = validate_config(prior_config)
        require(prior["generation"] < current["generation"]
                and destination_identity(prior) == destination_identity(target))
        prior_sha256 = digest(prior)
    else:
        require(prior_config is None)
        prior_sha256 = None
    captured_at = _timestamp(captured_at)
    reviewed_at = _timestamp(reviewed_at)
    require(isinstance(status, dict) and len(adapters.encode(status)) <= 128 * 1024)
    assessment = cutover_review(status, target["provider"])
    reasons = list(assessment["reasons"])
    if not 0 <= reviewed_at - captured_at <= MAX_REVIEW_AGE:
        reasons.append("snapshot_timestamp_outside_review_window")
    plan = {"schema": PLAN_SCHEMA, "intent": intent,
            "state": "hold" if reasons else "offline_review_ready",
            "source": route_identity(current), "target": route_identity(target),
            "rollback_reference_sha256": prior_sha256,
            "captured_at": captured_at, "reviewed_at": reviewed_at,
            "snapshot_sha256": digest(status), "queue_summary_sha256": assessment["summary_sha256"],
            "reasons": reasons, "capture_provenance_verified": False,
            "live_quiescence_verified": False, "credential_verified": False,
            "activation_authorized": False, "delivery_attempted": False}
    return {**plan, "plan_sha256": digest(plan)}


def verify_transition(plan, current, target, status, now, *, prior_config=None):
    """Recompute the entire review and reject stale or tampered plans.

    No authority is inferred from the digest or asserted capture timestamp.
    """
    require(isinstance(plan, dict))
    expected = transition_plan(current, target, status, plan["captured_at"],
                               plan["reviewed_at"], intent=plan["intent"], prior_config=prior_config)
    require(adapters.encode(plan) == adapters.encode(expected) and plan["state"] == "offline_review_ready")
    require(plan["reviewed_at"] <= _timestamp(now) <= plan["captured_at"] + MAX_REVIEW_AGE)
    return {"state": "offline_plan_verified", "plan_sha256": expected["plan_sha256"],
            "activation_authorized": False, "delivery_attempted": False}
