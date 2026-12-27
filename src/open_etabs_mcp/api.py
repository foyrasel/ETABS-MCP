"""Every call of the ETABS API, found in ETABS's own type library.

Nothing here lists the API: comtypes generates Python classes from the type
library of the ETABS that is installed, and their `_methods_` say each call's
parameters, directions and defaults. So a call added by a newer ETABS works
without a change here, and a call can be checked before it is made.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import Any

from .errors import EtabsError
from .table import Table

IN, OUT, RETVAL, OPTIONAL = 1, 2, 8, 16

_SCALARS = {
    "BSTR": "str",
    "VARIANT_BOOL": "bool",
    "VARIANT": "any",
    "c_double": "float",
    "c_float": "float",
}
_EMPTY = {"str": "", "bool": False, "float": 0.0, "int": 0, "any": None}


@dataclass(frozen=True)
class Param:
    name: str
    kind: str  # "str", "int", "float", "bool", "any", each with "[]" when an array
    given: bool  # the caller may give it
    returned: bool  # ETABS gives it back
    optional: bool = False
    default: Any = None


@dataclass(frozen=True)
class Method:
    name: str
    params: tuple[Param, ...]
    returns: str | None

    def signature(self, path: str) -> str:
        given = []
        for p in self.params:
            if not p.given:
                continue
            if p.returned:
                given.append(f"[{p.name}: {p.kind}]")  # may be left out: ETABS fills it
            elif p.optional:
                given.append(f"{p.name}: {p.kind} = {p.default!r}")
            else:
                given.append(f"{p.name}: {p.kind}")
        back = [f"{p.name}: {p.kind}" for p in self.params if p.returned]
        if self.gives_value(path) and self.returns:
            back.append(self.returns)
        return f"{path}({', '.join(given)}) -> {', '.join(back) or 'nothing'}"

    def gives_value(self, path: str) -> bool:
        """Whether what it returns is an answer (Count, GetPresentUnits) rather than ETABS's 0 for success."""
        if self.returns != "int":
            return self.returns is not None
        return is_read(path) and not any(p.returned for p in self.params)


def is_read(path: str) -> bool:
    """Whether a call leaves the model, the PC's files and ETABS's window as they were."""
    path = re.sub(r"^SapModel\.", "", path, flags=re.I)
    if path.lower().startswith("results."):
        return True  # results, and which cases they are read for
    name = path.rsplit(".", 1)[-1]
    # Get...CSVFile writes a file wherever it is told to.
    return bool(re.match(r"(Get|Count|Is|Verify)(?![a-z])", name)) and not name.lower().endswith("csvfile")


def _kind(ctype: Any) -> tuple[str, bool]:
    """The kind of a parameter's ctypes type, and whether it is passed by reference."""
    by_ref = False
    while True:
        item = getattr(ctype, "_itemtype_", None)  # a SAFEARRAY; itself a pointer, so looked at first
        if item is not None:
            return f"{_kind(item)[0]}[]", by_ref
        inner = getattr(ctype, "_type_", None)
        if inner is None or isinstance(inner, str) or ctype.__name__ in _SCALARS:
            return _SCALARS.get(ctype.__name__, "int"), by_ref
        ctype, by_ref = inner, True


def _interface(ctype: Any) -> Any:
    """The interface a property returns (POINTER(POINTER(cFrameObj)) -> cFrameObj), or None."""
    while ctype is not None and not isinstance(ctype, str):
        found = getattr(ctype, "__com_interface__", None)
        if found is not None:
            return found
        ctype = getattr(ctype, "_type_", None)
    return None


def interface_of(obj: Any) -> Any:
    found = getattr(type(obj), "__com_interface__", None)
    if found is None or not getattr(found, "_methods_", None):
        raise EtabsError(
            "ETABS's type library wasn't loaded, so its API can't be looked up. "
            "Register it by running RegisterETABS.exe in the ETABS folder as administrator."
        )
    return found


@cache
def methods_of(interface: Any) -> dict[str, Method]:
    out: dict[str, Method] = {}
    for spec in interface._methods_:
        if any(f in ("propget", "propput", "propputref") for f in spec.idlflags):
            continue
        params, returns = [], None
        for ctype, flags in zip(spec.argtypes, spec.paramflags or (), strict=True):
            way = flags[0]
            kind, _ = _kind(ctype)
            if way & RETVAL:
                returns = kind
                continue
            params.append(
                Param(
                    name=flags[1],
                    kind=kind,
                    given=bool(way & IN) or not way & OUT,
                    returned=bool(way & OUT),
                    optional=bool(way & OPTIONAL) or len(flags) > 2,
                    default=flags[2] if len(flags) > 2 else None,
                )
            )
        out[spec.name] = Method(spec.name, tuple(params), returns)
    return out


@cache
def children_of(interface: Any) -> dict[str, Any]:
    """The objects an object holds: SapModel's FrameObj, PropFrame's SDShape."""
    out = {}
    for spec in interface._methods_:
        if "propget" in spec.idlflags and spec.argtypes:
            child = _interface(spec.argtypes[-1])
            if child is not None and getattr(child, "_methods_", None):
                out[re.sub(r"^_get_", "", spec.name)] = child
    return out


def catalogue(interface: Any, prefix: str = "", above: tuple[Any, ...] = ()) -> Iterator[tuple[str, Method]]:
    """Every call that can be reached from `interface`, with its path."""
    for name, method in methods_of(interface).items():
        yield prefix + name, method
    for name, child in children_of(interface).items():
        if child is not interface and child not in above:
            yield from catalogue(child, f"{prefix}{name}.", (*above, interface))


def _pick(names: Any, wanted: str) -> str | None:
    return next((n for n in names if n.lower() == wanted.lower()), None)


def resolve(root: Any, path: str) -> tuple[Any, str, Method]:
    """The object a path leads to, the path as ETABS spells it, and the method at its end."""
    *objects, last = re.sub(r"^\s*SapModel\.", "", path, flags=re.I).strip().split(".")
    interface, obj, spelled = interface_of(root), root, []
    for part in objects:
        name = _pick(children_of(interface), part)
        if name is None:
            raise _unknown(root, path)
        interface = children_of(interface)[name]
        obj = getattr(obj, name)
        spelled.append(name)
    name = _pick(methods_of(interface), last)
    if name is None:
        raise _unknown(root, path)
    return obj, ".".join([*spelled, name]), methods_of(interface)[name]


def _unknown(root: Any, path: str) -> EtabsError:
    known = [p for p, _ in catalogue(interface_of(root))]
    lower = {p.lower(): p for p in known}
    near = [lower[m] for m in difflib.get_close_matches(path.lower(), lower, n=5, cutoff=0.5)]
    hint = f" Close to it: {', '.join(near)}." if near else ""
    return EtabsError(f'This ETABS has no API call "{path}".{hint} Look it up with etabs_api_search.')


def _convert(value: Any, kind: str, name: str, constants: dict[str, int]) -> Any:
    if kind.endswith("[]"):
        if not isinstance(value, (list, tuple)):
            raise EtabsError(f"{name} must be a list.")
        return [_convert(v, kind[:-2], name, constants) for v in value]
    if kind == "any":
        return value
    if kind == "str" and isinstance(value, str):
        return value
    if kind == "bool" and isinstance(value, bool):
        return value
    if kind == "float" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if kind == "int":
        if isinstance(value, str) and value in constants:
            return constants[value]
        if isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer():
            return int(value)
    wanted = {
        "str": "text",
        "bool": "true or false",
        "float": "a number",
        "int": "a whole number or a constant's name",
    }
    raise EtabsError(f"{name} must be {wanted[kind]}, not {value!r}.")


def arguments(method: Method, path: str, args: dict[str, Any], constants: dict[str, int]) -> list[Any]:
    """The arguments in ETABS's order, checked before anything is called."""
    left = {k.lower(): (k, v) for k, v in args.items()}
    out = []
    missing = []
    for p in method.params:
        if not p.given:
            continue
        if p.name.lower() in left:
            out.append(_convert(left.pop(p.name.lower())[1], p.kind, p.name, constants))
        elif p.returned:
            out.append([] if p.kind.endswith("[]") else _EMPTY[p.kind])
        elif p.optional:
            out.append(p.default)
        else:
            missing.append(p.name)
    if left or missing:
        problems = [f"unknown: {', '.join(k for k, _ in left.values())}"] if left else []
        problems += [f"missing: {', '.join(missing)}"] if missing else []
        raise EtabsError(f"Wrong arguments ({'; '.join(problems)}). The call is {method.signature(path)}.")
    return out


def call(root: Any, path: str, args: dict[str, Any], constants: dict[str, int] | None = None) -> dict[str, Any]:
    """Makes one call and returns what ETABS gave back, by name. A code other than 0 is an error."""
    obj, path, method = resolve(root, path)
    given = arguments(method, path, args, constants or {})
    raw = getattr(obj, method.name)(*given)
    names = [p.name for p in method.params if p.returned]
    if method.returns is not None:
        names.append("")
    # comtypes gives one output bare and several as a list.
    values = [raw] if len(names) == 1 else list(raw) if names else []
    out = dict(zip(names, values, strict=True))
    if method.returns is not None:
        returned = out.pop("")
        if method.gives_value(path):
            out["value"] = returned
        elif returned != 0:
            raise EtabsError(f"ETABS refused {path} (it returned {returned}).")
    return out


def as_table(path: str, result: dict[str, Any]) -> Table | None:
    """A result whose lists run in parallel (a name, a case, a force...) as a table; None for any other."""
    lists = {k: v for k, v in result.items() if isinstance(v, (list, tuple))}
    if not lists:
        return None
    n = max(len(v) for v in lists.values())
    columns = {k: v for k, v in lists.items() if len(v) == n}
    notes = [f"{k} = {v}" for k, v in result.items() if k not in columns]
    rows = [list(r) for r in zip(*columns.values(), strict=True)]
    return Table(path, list(columns), rows, [], notes)
