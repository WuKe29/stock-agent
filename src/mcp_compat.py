"""Compatibility shim for MCP servers whose output schemas don't match reality.

Longbridge's MCP server declares several numeric fields as `integer` but sends
them as strings (e.g. `company.employees` -> "115849"). The MCP SDK validates
structured content against the declared schema and raises RuntimeError, which
aborts an otherwise perfectly usable tool call.

`install()` patches the client session so that, before validation, numeric
strings are coerced to the type the schema asks for. Anything still invalid is
logged and allowed through — a server-side schema bug should never break a
conversation, and the text content the model actually reads stays intact.
"""

import logging

logger = logging.getLogger(__name__)

_INSTALLED = False


def _schema_types(schema: dict) -> set[str]:
    t = schema.get("type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return set(t)
    return set()


def _coerce(value, schema):
    """Recursively coerce `value` toward what `schema` declares. Best effort."""
    if not isinstance(schema, dict):
        return value

    for key in ("anyOf", "oneOf", "allOf"):
        for sub in schema.get(key) or []:
            value = _coerce(value, sub)

    types = _schema_types(schema)

    if isinstance(value, dict):
        props = schema.get("properties") or {}
        extra = schema.get("additionalProperties")
        return {
            k: _coerce(v, props[k]) if k in props
            else (_coerce(v, extra) if isinstance(extra, dict) else v)
            for k, v in value.items()
        }

    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            return [_coerce(v, items) for v in value]
        return value

    if isinstance(value, str) and types & {"integer", "number"}:
        text = value.strip()
        try:
            if "integer" in types:
                return int(float(text))       # "2215" / "2215.0" -> 2215
            return float(text)
        except (TypeError, ValueError):
            return value                      # not numeric, leave for validation

    return value


def install() -> None:
    """Patch ClientSession._validate_tool_result to be tolerant. Idempotent."""
    global _INSTALLED
    if _INSTALLED:
        return

    from mcp.client.session import ClientSession

    async def _lenient_validate(self, name, result):
        schema = self._tool_output_schemas.get(name)
        if schema is None or result.structuredContent is None:
            return
        from jsonschema import ValidationError, validate

        coerced = _coerce(result.structuredContent, schema)
        try:
            validate(coerced, schema)
            result.structuredContent = coerced
        except ValidationError as e:
            logger.warning(
                "MCP tool %r returned structured content that violates its own "
                "output schema (%s); passing it through unvalidated.",
                name, str(e).splitlines()[0],
            )

    ClientSession._validate_tool_result = _lenient_validate
    _INSTALLED = True
