"""Generate ``vgi_aws/manifest.json`` from the installed botocore service models.

The manifest holds the *decisions* the worker cannot safely make at startup, one
entry per exposed operation:

  - that the operation is read-only (the allowlist below is the only gate),
  - where its rows are (``rows``: the one list of structures in the response),
  - how it paginates (``in``/``out`` tokens), including the ~900 operations that
    return a continuation token but have no botocore paginator,
  - which input members the worker owns and hides (tokens, page size),
  - whether the result holds credentials (``sensitive``: never cached),
  - whether the service is global, or the operation account-wide (one call, not one
    per region).

Shapes are not copied: the worker reads column and argument types from botocore
itself, which is why the manifest is stamped with the botocore version and
pyproject.toml pins it.

    python tools/generate_manifest.py            # report only
    python tools/generate_manifest.py --emit     # write vgi_aws/manifest.json
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path
from typing import Any

import botocore
import botocore.session
from botocore import xform_name
from botocore.model import OperationModel, Shape

MANIFEST = Path(__file__).resolve().parent.parent / "vgi_aws" / "manifest.json"

#: An operation is exposed only if its name starts with one of these. AWS models
#: carry no read-only flag, so the verb is the gate; DENY removes the exceptions.
READ_PREFIXES = (
    "List",
    "Describe",
    "Get",
    "Search",
    "BatchGet",
    "BatchDescribe",
    "Lookup",
    "Scan",
    "Query",
    "Select",
)

#: Read-shaped names that change state. ``service.Operation``.
DENY = {
    # Create an identity the first time they are called for a login.
    "cognito-identity.GetId",
    "cognito-identity.GetOpenIdToken",
    "cognito-identity.GetOpenIdTokenForDeveloperIdentity",
    # Documented as "gets", but issues the account's registration code on first use.
    "iot.GetRegistrationCode",
}

#: Regional endpoints that all give the same account-wide answer. Fanning these out
#: would repeat every row once per region, so they are called in one region only.
#: A whole service (``sts``) or one ``service.Operation``.
ACCOUNT_WIDE = {"sts", "s3.ListBuckets"}

#: A response member named like this is a continuation token, if an input pairs with it.
_TOKEN_NAME = re.compile(r"(token|marker|cursor)$", re.IGNORECASE)
#: ...unless it is one of these, which are credentials or request ids, not cursors.
_NOT_A_CURSOR = re.compile(
    r"^(client|idempotency|access|id|refresh|session|authorization|security|upload|bearer|auth|"
    r"registration|approval|confirmation|sync|sync_session|device|sso|api|csrf|identity|task|"
    r"callback|continuation_?sequence)?_?token$",
    re.IGNORECASE,
)
_LIMIT_NAMES = {
    "maxresults",
    "limit",
    "maxitems",
    "maxrecords",
    "pagesize",
    "max_results",
    "maxpagesize",
    "size",
}
_SENSITIVE_NAME = re.compile(r"(Token|Password|Secret|Credential|PrivateKey|AccessKey)", re.IGNORECASE)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _is_row_struct(shape: Shape) -> bool:
    return (
        shape.type_name == "structure"
        and bool(shape.members)
        and not getattr(shape, "is_document_type", False)
    )


def _resolve(shape: Shape, path: str) -> Shape | None:
    cur = shape
    for part in path.split("."):
        if cur.type_name != "structure" or part not in cur.members:
            return None
        cur = cur.members[part]
    return cur


def _rows_path(out: Shape | None, paginator: dict[str, Any] | None) -> str | None:
    """The response member holding the rows: the one list of structures, if there is one."""
    if out is None:
        return None
    keys = _as_list((paginator or {}).get("result_key"))
    if len(keys) == 1 and re.fullmatch(r"[A-Za-z0-9_.]+", keys[0]):
        target = _resolve(out, keys[0])
        if target is not None and target.type_name == "list" and _is_row_struct(target.member):
            return keys[0]
    if len(keys) > 1:
        return None  # several result lists: one row per response page
    lists = [n for n, m in out.members.items() if m.type_name == "list" and _is_row_struct(m.member)]
    return lists[0] if len(lists) == 1 else None


def _detect_tokens(op: OperationModel) -> tuple[list[str], list[str]] | str | None:
    """Pair an output continuation token with its input, for operations without a paginator.

    Returns ``(inputs, outputs)``, ``None`` when the operation does not paginate, or
    a reason string when it returns a cursor nothing can be paired with. The caller
    drops the operation in that case: an unpaged scan would silently return page one.
    """
    out, inp = op.output_shape, op.input_shape
    if out is None:
        return None
    outs = [
        n
        for n, m in out.members.items()
        if m.type_name == "string" and _TOKEN_NAME.search(n) and not _NOT_A_CURSOR.match(n)
    ]
    if not outs:
        return None
    in_members = {} if inp is None else {n.lower(): n for n, m in inp.members.items()}
    pairs: list[tuple[str, str]] = []
    for name in outs:
        low = name.lower()
        bare = low.removeprefix("next")
        candidates = [low, bare, "next" + bare, "starting" + bare, "start" + bare, "starting_" + bare]
        match = next((in_members[c] for c in candidates if c in in_members), None)
        if match is not None:
            pairs.append((match, name))
    if len({i for i, _ in pairs}) == 1 and len(pairs) > 1:
        # The response echoes the request's token next to the new one: keep the new one.
        pairs = [p for p in pairs if p[1].lower().startswith("next")][:1] or pairs
    if len(pairs) == 1:
        return [pairs[0][0]], [pairs[0][1]]
    if pairs:
        # Compound cursors must be advanced together and need hand-written rules.
        return f"returns several cursors ({', '.join(o for _, o in pairs)})"
    looks_like_cursor = [n for n in outs if re.match(r"(next|marker|pagination|page)", n, re.IGNORECASE)]
    if looks_like_cursor:
        return f"returns cursor {looks_like_cursor[0]!r} with no matching input"
    return None


def _has_sensitive(shape: Shape | None, seen: set[str] | None = None) -> bool:
    if shape is None:
        return False
    seen = seen if seen is not None else set()
    if shape.name in seen:
        return False
    seen.add(shape.name)
    if shape.metadata.get("sensitive"):
        return True
    if shape.type_name == "structure":
        return any(_has_sensitive(m, seen) for m in shape.members.values())
    if shape.type_name == "list":
        return _has_sensitive(shape.member, seen)
    if shape.type_name == "map":
        return _has_sensitive(shape.value, seen)
    return False


def build() -> tuple[dict[str, Any], collections.Counter[str], list[str]]:
    session = botocore.session.get_session()
    loader = session.get_component("data_loader")
    partition = loader.load_data("endpoints")["partitions"][0]
    stats: collections.Counter[str] = collections.Counter()
    dropped: list[str] = []
    services: dict[str, Any] = {}

    for service in sorted(session.get_available_services()):
        model = session.get_service_model(service)
        try:
            paginators = loader.load_service_model(service, "paginators-1", model.api_version)["pagination"]
        except Exception:  # noqa: BLE001 - a service without a paginators file
            paginators = {}
        endpoint = partition["services"].get(model.endpoint_prefix, {})
        regions = session.get_available_regions(service)
        is_global = bool(endpoint.get("partitionEndpoint")) and not regions

        ops: dict[str, Any] = {}
        names: dict[str, str] = {}
        for op_name in sorted(model.operation_names):
            stats["operations"] += 1
            if not op_name.startswith(READ_PREFIXES):
                continue
            stats["read_shaped"] += 1
            if f"{service}.{op_name}" in DENY:
                stats["dropped_denied"] += 1
                continue
            op = model.operation_model(op_name)
            if op.has_streaming_output or op.has_event_stream_output or op.has_streaming_input:
                stats["dropped_streaming"] += 1
                continue

            entry: dict[str, Any] = {"name": xform_name(op_name)}
            hide: list[str] = []
            paginator = paginators.get(op_name)
            if paginator:
                entry["in"] = _as_list(paginator["input_token"])
                entry["out"] = _as_list(paginator["output_token"])
                if paginator.get("more_results"):
                    entry["more"] = paginator["more_results"]
                hide += entry["in"] + _as_list(paginator.get("limit_key"))
                stats["paginated_botocore"] += 1
            else:
                detected = _detect_tokens(op)
                if isinstance(detected, str):
                    stats["dropped_unpageable"] += 1
                    dropped.append(f"{service}.{op_name}: {detected}")
                    continue
                if detected is not None:
                    entry["in"], entry["out"] = detected
                    hide += entry["in"]
                    if op.input_shape is not None:
                        hide += [n for n in op.input_shape.members if n.lower() in _LIMIT_NAMES]
                    stats["paginated_detected"] += 1
                else:
                    stats["unpaginated"] += 1
            if op.input_shape is not None:
                required = set(op.input_shape.required_members)
                hide = [h for h in dict.fromkeys(hide) if h in op.input_shape.members and h not in required]
            if hide:
                entry["hide"] = hide

            rows = _rows_path(op.output_shape, paginator)
            if rows:
                entry["rows"] = rows
                stats["rows_items"] += 1
            else:
                stats["rows_response"] += 1
            if _has_sensitive(op.output_shape) or _SENSITIVE_NAME.search(op_name):
                entry["sensitive"] = True
                stats["sensitive"] += 1

            if service in ACCOUNT_WIDE or f"{service}.{op_name}" in ACCOUNT_WIDE:
                entry["once"] = True

            if entry["name"] in names:
                raise SystemExit(
                    f"{service}: {op_name} and {names[entry['name']]} both map to {entry['name']}"
                )
            names[entry["name"]] = op_name
            ops[op_name] = entry
            stats["exposed"] += 1

        if ops:
            svc: dict[str, Any] = {"schema": service.replace("-", "_"), "operations": ops}
            if is_global:
                svc["global"] = True
                stats["global_services"] += 1
            services[service] = svc
            stats["services"] += 1

    manifest = {"botocore": botocore.__version__, "services": services}
    return manifest, stats, dropped


def dump(manifest: dict[str, Any]) -> str:
    """One operation per line, so a botocore bump diffs as the operations that changed."""
    lines = ["{", f' "botocore": {json.dumps(manifest["botocore"])},', ' "services": {']
    services = manifest["services"]
    for i, (service, svc) in enumerate(services.items()):
        head = {k: v for k, v in svc.items() if k != "operations"}
        lines.append(f'  {json.dumps(service)}: {json.dumps(head)[:-1]}, "operations": {{')
        ops = svc["operations"]
        for j, (op_name, entry) in enumerate(ops.items()):
            comma = "," if j < len(ops) - 1 else ""
            lines.append(f"   {json.dumps(op_name)}: {json.dumps(entry)}{comma}")
        lines.append("  }}" + ("," if i < len(services) - 1 else ""))
    lines += [" }", "}"]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--emit", action="store_true", help="write vgi_aws/manifest.json")
    parser.add_argument("--dropped", action="store_true", help="list operations dropped as unpageable")
    args = parser.parse_args()

    manifest, stats, dropped = build()
    print(f"botocore {manifest['botocore']}")
    for key, value in stats.items():
        print(f"  {key:22} {value:>6}")
    if args.dropped:
        print("\n".join(dropped))
    if args.emit:
        text = dump(manifest)
        json.loads(text)  # the hand-rolled layout must stay valid JSON
        MANIFEST.write_text(text)
        print(f"wrote {MANIFEST} ({len(text) / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
