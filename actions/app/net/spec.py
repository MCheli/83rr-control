"""The official UniFi Network Integration API spec, and request-body validation against it.

unifi_integration_v<version>.json (next to this file) is Ubiquiti's published
OpenAPI document (https://apidoc-cdn.ui.com/network/v<version>/integration.json),
saved as is.
The validator covers what that document uses: $ref, allOf, discriminator
(mapping on a property), properties / required, type, enum, format uuid,
minimum / maximum, minLength, minItems / maxItems, uniqueItems, and unknown
fields. It is a pre-check that gives clear errors before anything is sent; the
controller still validates every request itself.
"""

from __future__ import annotations

import json
import re
from functools import cached_property
from pathlib import Path
from typing import Any

SPEC_VERSION = "11.1.61"
_HERE = Path(__file__).resolve().parent
SPEC_PATH = _HERE / f"unifi_integration_v{SPEC_VERSION}.json"
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MAX_ERRORS = 20
MAX_DEPTH = 60


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", str(s).upper())


class Spec:
    def __init__(self, doc: dict):
        self.doc = doc
        self.schemas: dict = doc.get("components", {}).get("schemas", {})

    @classmethod
    def load(cls, path: str | Path | None = None) -> Spec:
        return cls(json.loads(Path(path or SPEC_PATH).read_text()))

    @cached_property
    def version(self) -> str:
        return str(self.doc.get("info", {}).get("version", SPEC_VERSION))

    def operation(self, method: str, template: str) -> dict | None:
        return self.doc.get("paths", {}).get(template, {}).get(method.lower())

    def request_schema(self, method: str, template: str) -> dict | None:
        op = self.operation(method, template)
        if not op:
            return None
        return (
            op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
        )

    # ── schema helpers ──────────────────────────────────────────────────

    def resolve(self, node: Any) -> dict:
        for _ in range(50):
            if not (isinstance(node, dict) and "$ref" in node):
                break
            node = self.schemas.get(node["$ref"].rsplit("/", 1)[-1], {})
        return node if isinstance(node, dict) else {}

    def _branch(self, node: dict, value: Any) -> dict | None:
        """The schema the discriminator selects for `value`, or None."""
        disc = node.get("discriminator") or {}
        prop = disc.get("propertyName")
        if not prop or not isinstance(value, dict) or value.get(prop) is None:
            return None
        tag = value[prop]
        mapping = disc.get("mapping") or {}
        if tag in mapping:
            return self.resolve({"$ref": mapping[tag]})
        by_norm = {_norm(k): v for k, v in mapping.items()}
        if _norm(tag) in by_norm:
            return self.resolve({"$ref": by_norm[_norm(tag)]})
        return None

    def _includes(self, branch: dict, node: dict) -> bool:
        return any(self.resolve(s) is node for s in branch.get("allOf", []))

    def known_properties(
        self, node: Any, value: Any, follow_branch: bool = True, depth: int = 0
    ) -> set[str] | None:
        """Field names allowed for `value` under `node`, or None when the object is free-form."""
        node = self.resolve(node)
        if depth > MAX_DEPTH:
            return None
        if not (node.get("properties") or node.get("allOf") or node.get("discriminator")):
            return None
        names: set[str] = set(node.get("properties", {}))
        for sub in node.get("allOf", []):
            sub_names = self.known_properties(sub, value, False, depth + 1)
            if sub_names is None:
                return None
            names |= sub_names
        if follow_branch and node.get("discriminator"):
            branch = self._branch(node, value)
            if branch is not None and branch is not node:
                sub_names = self.known_properties(branch, value, False, depth + 1)
                if sub_names is None:
                    return None
                names |= sub_names
        return names

    # ── validation ──────────────────────────────────────────────────────

    def validate(self, schema: dict | None, value: Any) -> list[str]:
        """Problems with `value` against `schema` (empty list: valid)."""
        errors: list[str] = []
        if schema is not None:
            self._value(schema, value, "body", errors, 0)
        return list(dict.fromkeys(errors))[:MAX_ERRORS]

    def _value(self, node: Any, value: Any, path: str, errors: list[str], depth: int) -> None:
        """Validate one value fully (constraints, then unknown fields of an object)."""
        node = self.resolve(node)
        if not node or len(errors) >= MAX_ERRORS or depth > MAX_DEPTH:
            return
        self._constraints(node, value, path, errors, depth, use_disc=True)
        if isinstance(value, dict):
            known = self.known_properties(node, value)
            if known is not None:
                for k in value:
                    if k not in known:
                        errors.append(
                            f"{path}.{k}: not a field of this object in the UniFi API (v{self.version})"
                        )

    def _constraints(
        self, node: dict, value: Any, path: str, errors: list[str], depth: int, use_disc: bool
    ) -> None:
        if len(errors) >= MAX_ERRORS or depth > MAX_DEPTH:
            return
        disc = node.get("discriminator")
        if disc and use_disc:
            prop = disc["propertyName"]
            options = ", ".join(sorted(disc.get("mapping", {})))
            if not isinstance(value, dict):
                errors.append(f"{path}: must be an object")
                return
            if value.get(prop) is None:
                errors.append(f"{path}.{prop}: required (one of {options})")
                return
            branch = self._branch(node, value)
            if branch is None:
                enum = self.resolve(node.get("properties", {}).get(prop, {})).get("enum")
                if not (enum and value[prop] in enum):
                    errors.append(f"{path}.{prop}: {value[prop]!r} is not one of {options}")
                    return
            elif branch is not node:
                self._constraints(branch, value, path, errors, depth + 1, use_disc=False)
                if self._includes(branch, node):
                    return  # the branch already checked this node through allOf

        for sub in node.get("allOf", []):
            self._constraints(self.resolve(sub), value, path, errors, depth + 1, use_disc=False)

        typ = node.get("type")
        if typ == "object" or "properties" in node or "required" in node:
            if not isinstance(value, dict):
                errors.append(f"{path}: must be an object")
                return
            for req in node.get("required", []):
                if value.get(req) is None:
                    errors.append(f"{path}.{req}: required")
            for name, sub in node.get("properties", {}).items():
                if value.get(name) is not None:
                    self._value(sub, value[name], f"{path}.{name}", errors, depth + 1)
            return
        if value is None:
            return
        if typ == "array":
            if not isinstance(value, list):
                errors.append(f"{path}: must be a list")
                return
            if "minItems" in node and len(value) < node["minItems"]:
                errors.append(f"{path}: needs at least {node['minItems']} item(s)")
            if "maxItems" in node and len(value) > node["maxItems"]:
                errors.append(f"{path}: at most {node['maxItems']} item(s)")
            if node.get("uniqueItems"):
                dumped = [json.dumps(v, sort_keys=True) for v in value]
                if len(set(dumped)) != len(dumped):
                    errors.append(f"{path}: items must be unique")
            if "items" in node:
                for i, item in enumerate(value):
                    self._value(node["items"], item, f"{path}[{i}]", errors, depth + 1)
            return
        if typ == "string":
            if not isinstance(value, str):
                errors.append(f"{path}: must be a string")
                return
            if "minLength" in node and len(value) < node["minLength"]:
                errors.append(f"{path}: must not be empty")
            if node.get("format") == "uuid" and not _UUID.match(value):
                errors.append(f"{path}: must be a UUID")
        elif typ == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            errors.append(f"{path}: must be an integer")
            return
        elif typ == "number" and (not isinstance(value, int | float) or isinstance(value, bool)):
            errors.append(f"{path}: must be a number")
            return
        elif typ == "boolean" and not isinstance(value, bool):
            errors.append(f"{path}: must be true or false")
            return
        if "enum" in node and value not in node["enum"]:
            errors.append(f"{path}: {value!r} is not one of {', '.join(map(str, node['enum']))}")
        if isinstance(value, int | float) and not isinstance(value, bool):
            if "minimum" in node and value < node["minimum"]:
                errors.append(f"{path}: must be at least {node['minimum']}")
            if "maximum" in node and value > node["maximum"]:
                errors.append(f"{path}: must be at most {node['maximum']}")
