"""Minimal stand-in for pydantic v2 (Android / Chaquopy: pydantic-core has no Android build).

Implements exactly the subset anime-sh's config layer uses (anime_sh/config/schema.py and
loader.py): BaseModel with annotated defaults, Field(default / default_factory / ge / gt / le / lt /
min_length / max_length), field_validator (mode "after"/"before"), nested models filled from dicts,
list[...] / Optional / bool / int / float / str coercion in pydantic's lax mode, model_fields,
model_dump, model_validate, model_copy, extra="ignore" | "forbid" | "allow".

NOT a general pydantic. Anything else raises AttributeError / NotImplementedError rather than
silently behaving differently. tests/unit/test_android_pydantic_shim.py compares it with the real
thing on anime-sh's config.
"""

from __future__ import annotations

import copy
import json
import types
import typing
from typing import Any, Union, get_args, get_origin

__all__ = ["BaseModel", "Field", "field_validator", "ValidationError", "ConfigDict"]

ConfigDict = dict            # pydantic.ConfigDict is a TypedDict: calling it builds a dict


class _Undefined:
    def __repr__(self):
        return "PydanticUndefined"

    def __bool__(self):
        return False


PydanticUndefined = _Undefined()


class ValidationError(ValueError):
    """Raised for invalid input; `errors()` lists {loc, msg, type, input}."""

    def __init__(self, title: str, errors: list[dict]):
        self._errors = errors
        self.title = title
        lines = [f"{len(errors)} validation error{'s' if len(errors) != 1 else ''} for {title}"]
        for e in errors:
            lines.append(".".join(str(x) for x in e["loc"]))
            lines.append(f"  {e['msg']} [type={e['type']}, input_value={e.get('input')!r}]")
        super().__init__("\n".join(lines))

    def errors(self) -> list[dict]:
        return list(self._errors)

    def error_count(self) -> int:
        return len(self._errors)


class FieldInfo:
    def __init__(self, default: Any = PydanticUndefined, *, default_factory=None, **constraints):
        self.default = default
        self.default_factory = default_factory
        self.annotation: Any = None
        self.module = ""
        known = {"ge", "gt", "le", "lt", "min_length", "max_length", "description", "title", "alias"}
        unknown = set(constraints) - known
        if unknown:
            raise NotImplementedError(f"pydantic shim: Field({', '.join(sorted(unknown))}) is not supported")
        self.constraints = {k: v for k, v in constraints.items() if k in ("ge", "gt", "le", "lt", "min_length", "max_length")}
        self.description = constraints.get("description")

    def is_required(self) -> bool:
        return self.default is PydanticUndefined and self.default_factory is None

    def get_default(self):
        if self.default_factory is not None:
            return self.default_factory()
        return copy.deepcopy(self.default)

    def __repr__(self):
        return f"FieldInfo(annotation={self.annotation!r}, required={self.is_required()})"


def Field(default: Any = PydanticUndefined, *, default_factory=None, **kw) -> Any:   # noqa: N802
    if default is not PydanticUndefined and default_factory is not None:
        raise TypeError("cannot specify both default and default_factory")
    return FieldInfo(default, default_factory=default_factory, **kw)


class _FieldValidator:
    def __init__(self, fields: tuple[str, ...], mode: str, func):
        self.fields, self.mode, self.func = fields, mode, func


def field_validator(*fields: str, mode: str = "after", **_ignored):
    if mode not in ("after", "before"):
        raise NotImplementedError(f"pydantic shim: field_validator mode={mode!r}")

    def deco(f):
        return _FieldValidator(fields, mode, f)
    return deco


# --------------------------------------------------------------------------- coercion
_TRUE = {"1", "on", "t", "true", "y", "yes"}
_FALSE = {"0", "off", "f", "false", "n", "no"}


class _Fail(Exception):
    def __init__(self, type_, msg):
        self.type, self.msg = type_, msg


def _is_model(tp) -> bool:
    return isinstance(tp, type) and issubclass(tp, BaseModel)


def _coerce(v: Any, tp: Any) -> Any:
    if tp is Any or tp is None and v is None:
        return v
    if tp is None or tp is type(None):
        if v is None:
            return None
        raise _Fail("none_required", "Input should be None")
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        args = get_args(tp)
        if v is None and type(None) in args:
            return None
        errs = []
        for a in args:
            if a is type(None):
                continue
            try:
                return _coerce(v, a)
            except _Fail as e:
                errs.append(e)
        raise errs[0] if len(errs) == 1 else _Fail("union", "Input should be a valid value for any union member")
    if origin in (list, set, tuple, frozenset) or tp in (list, set, tuple, frozenset):
        if isinstance(v, (str, bytes)) or not isinstance(v, (list, tuple, set, frozenset)):
            raise _Fail(f"{(origin or tp).__name__}_type", "Input should be a valid list")
        item = get_args(tp)[0] if get_args(tp) else Any
        out = [_coerce(x, item) for x in v]
        base = origin or tp
        return out if base is list else base(out)
    if origin is dict or tp is dict:
        if not isinstance(v, dict):
            raise _Fail("dict_type", "Input should be a valid dictionary")
        kt, vt = (get_args(tp) + (Any, Any))[:2] if get_args(tp) else (Any, Any)
        return {_coerce(k, kt): _coerce(x, vt) for k, x in v.items()}
    if _is_model(tp):
        if isinstance(v, tp):
            return v
        if isinstance(v, dict):
            return tp.model_validate(v)
        raise _Fail("model_type", "Input should be a valid dictionary or instance of " + tp.__name__)
    if tp is bool:
        if isinstance(v, bool):
            return v
        if isinstance(v, int) and v in (0, 1):
            return bool(v)
        if isinstance(v, float) and v in (0.0, 1.0):
            return bool(v)
        if isinstance(v, str):
            low = v.strip().lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
        raise _Fail("bool_parsing", "Input should be a valid boolean, unable to interpret input")
    if tp is int:
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            if v == int(v):
                return int(v)
            raise _Fail("int_from_float", "Input should be a valid integer, got a number with a fractional part")
        if isinstance(v, str):
            try:
                return int(v.strip())
            except ValueError:
                try:
                    f = float(v.strip())
                    if f == int(f):
                        return int(f)
                except (ValueError, OverflowError):
                    pass
            raise _Fail("int_parsing", "Input should be a valid integer, unable to parse string as an integer")
        raise _Fail("int_type", "Input should be a valid integer")
    if tp is float:
        if isinstance(v, bool):
            return float(v)
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            try:
                return float(v.strip())
            except ValueError:
                raise _Fail("float_parsing", "Input should be a valid number, unable to parse string as a number") from None
        raise _Fail("float_type", "Input should be a valid number")
    if tp is str:
        if isinstance(v, str):
            return v
        raise _Fail("string_type", "Input should be a valid string")
    if isinstance(tp, type):
        if isinstance(v, tp):
            return v
        raise _Fail("is_instance_of", f"Input should be an instance of {tp.__name__}")
    return v


def _check_constraints(v: Any, c: dict) -> None:
    if "ge" in c and not v >= c["ge"]:
        raise _Fail("greater_than_equal", f"Input should be greater than or equal to {c['ge']}")
    if "gt" in c and not v > c["gt"]:
        raise _Fail("greater_than", f"Input should be greater than {c['gt']}")
    if "le" in c and not v <= c["le"]:
        raise _Fail("less_than_equal", f"Input should be less than or equal to {c['le']}")
    if "lt" in c and not v < c["lt"]:
        raise _Fail("less_than", f"Input should be less than {c['lt']}")
    if "min_length" in c and len(v) < c["min_length"]:
        raise _Fail("too_short", f"Input should have at least {c['min_length']} items after validation")
    if "max_length" in c and len(v) > c["max_length"]:
        raise _Fail("too_long", f"Input should have at most {c['max_length']} items after validation")


# --------------------------------------------------------------------------- BaseModel
class _Meta(type):
    def __new__(mcls, name, bases, ns, **kw):
        cls = super().__new__(mcls, name, bases, ns, **kw)
        own_validators = [v for v in ns.values() if isinstance(v, _FieldValidator)]
        validators: list[_FieldValidator] = []
        for b in reversed(cls.__mro__[1:]):
            validators += getattr(b, "_validators_own", [])
        cls._validators_own = own_validators
        cls._validators = validators + own_validators
        cls._fields_resolved = False
        cfg: dict = {}
        for b in reversed(cls.__mro__):
            cfg.update(b.__dict__.get("model_config", {}) or {})
        cls._cfg = cfg
        # fields: inherited first, then own annotations (annotations may be strings)
        fields: dict[str, FieldInfo] = {}
        for b in reversed(cls.__mro__[1:]):
            fields.update(getattr(b, "_raw_fields", {}))
        raw_ann = ns.get("__annotations__", {})
        own: dict[str, FieldInfo] = {}
        for fname, ann in raw_ann.items():
            if fname.startswith("_") or fname == "model_config" or _is_classvar(ann):
                continue
            default = ns.get(fname, PydanticUndefined)
            fi = default if isinstance(default, FieldInfo) else FieldInfo(default)
            fi.annotation = ann
            fi.module = ns.get("__module__", "")
            own[fname] = fi
        fields.update(own)
        cls._raw_fields = fields
        return cls

    @property
    def model_fields(cls) -> dict[str, FieldInfo]:
        cls._resolve()
        return cls._raw_fields


def _is_classvar(ann) -> bool:
    return isinstance(ann, str) and ann.replace(" ", "").startswith(("ClassVar", "typing.ClassVar"))


class BaseModel(metaclass=_Meta):
    model_config: dict = {}

    @classmethod
    def _resolve(cls) -> None:
        if cls._fields_resolved:
            return
        import sys
        for fname, fi in cls._raw_fields.items():
            if isinstance(fi.annotation, str):
                ns = dict(vars(sys.modules[fi.module])) if fi.module in sys.modules else {}
                ns.setdefault("typing", typing)
                try:
                    fi.annotation = eval(fi.annotation, ns)               # noqa: S307 - the model's own source
                except NameError as e:
                    raise NameError(f"cannot resolve annotation of {cls.__name__}.{fname}: {e}") from e
        cls._fields_resolved = True

    def __init__(self, **data: Any) -> None:
        validated = type(self)._validate_dict(data)
        self.__dict__.update(validated)

    # -- validation ---------------------------------------------------------
    @classmethod
    def _validate_dict(cls, data: Any) -> dict:
        cls._resolve()
        if not isinstance(data, dict):
            raise ValidationError(cls.__name__, [{"loc": (), "type": "model_type", "input": data,
                                                  "msg": "Input should be a valid dictionary or instance of " + cls.__name__}])
        extra = cls._cfg.get("extra", "ignore")
        errors: list[dict] = []
        out: dict[str, Any] = {}
        for fname, fi in cls._raw_fields.items():
            key = fname
            if key not in data:
                if fi.is_required():
                    errors.append({"loc": (fname,), "type": "missing", "msg": "Field required", "input": data})
                else:
                    out[fname] = fi.get_default()
                continue
            value = data[key]
            try:
                for v in cls._validators:
                    if v.mode == "before" and fname in v.fields:
                        value = _call_validator(v, cls, value)
                value = _coerce(value, fi.annotation)
                _check_constraints(value, fi.constraints)
                for v in cls._validators:
                    if v.mode == "after" and fname in v.fields:
                        value = _call_validator(v, cls, value)
            except ValidationError as e:                  # nested model
                for er in e.errors():
                    errors.append({**er, "loc": (fname,) + tuple(er["loc"])})
                continue
            except _Fail as e:
                errors.append({"loc": (fname,), "type": e.type, "msg": e.msg, "input": value})
                continue
            except (ValueError, AssertionError) as e:
                errors.append({"loc": (fname,), "type": "value_error", "msg": f"Value error, {e}", "input": value})
                continue
            out[fname] = value
        if extra == "forbid":
            for k in data:
                if k not in cls._raw_fields:
                    errors.append({"loc": (k,), "type": "extra_forbidden", "msg": "Extra inputs are not permitted",
                                   "input": data[k]})
        elif extra == "allow":
            for k in data:
                if k not in cls._raw_fields:
                    out[k] = data[k]
        if errors:
            raise ValidationError(cls.__name__, errors)
        return out

    @classmethod
    def model_validate(cls, obj: Any, **_kw):
        if isinstance(obj, cls):
            return obj
        inst = cls.__new__(cls)
        inst.__dict__.update(cls._validate_dict(obj))
        return inst

    # -- output -------------------------------------------------------------
    def model_dump(self, **_kw) -> dict:
        return {name: _dump(getattr(self, name)) for name in type(self)._raw_fields if name in self.__dict__} | \
            ({k: _dump(v) for k, v in self.__dict__.items() if k not in type(self)._raw_fields}
             if type(self)._cfg.get("extra") == "allow" else {})

    def model_copy(self, *, update: dict | None = None, deep: bool = False):
        inst = type(self).__new__(type(self))
        inst.__dict__.update(copy.deepcopy(self.__dict__) if deep else dict(self.__dict__))
        if update:
            inst.__dict__.update(update)
        return inst

    def __eq__(self, other):
        return type(other) is type(self) and self.__dict__ == other.__dict__

    def __repr__(self):
        return f"{type(self).__name__}(" + ", ".join(f"{k}={v!r}" for k, v in self.__dict__.items()) + ")"

    __hash__ = None  # type: ignore[assignment]


def _call_validator(v: _FieldValidator, cls, value):
    f = v.func
    if isinstance(f, (classmethod, staticmethod)):
        f = f.__func__ if isinstance(f, staticmethod) else f.__get__(None, cls)
    elif callable(f):
        f = types.MethodType(f, cls)
    return f(value)


def _dump(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump()
    if isinstance(v, list):
        return [_dump(x) for x in v]
    if isinstance(v, tuple):
        return tuple(_dump(x) for x in v)
    if isinstance(v, dict):
        return {k: _dump(x) for k, x in v.items()}
    return v


def _json_loads(s: str) -> Any:        # used by pydantic_settings
    return json.loads(s)
