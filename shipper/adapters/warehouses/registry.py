"""Plugin registry for overseas warehouse adapters."""

from __future__ import annotations

from typing import Type

from shipper.adapters.warehouses.base import BaseWarehouseAdapter
from shipper.config import WarehouseProfile

_REGISTRY: dict[str, Type[BaseWarehouseAdapter]] = {}


def register_warehouse(adapter_cls: Type[BaseWarehouseAdapter]) -> Type[BaseWarehouseAdapter]:
    """Class decorator to register a warehouse adapter by its `warehouse_type`."""
    key = (adapter_cls.warehouse_type or "").strip().lower()
    if not key:
        raise ValueError(f"{adapter_cls.__name__} must define a non-empty `warehouse_type`")
    _REGISTRY[key] = adapter_cls
    return adapter_cls


def list_warehouses() -> list[str]:
    """Return all registered warehouse adapter names."""
    _ensure_builtin_loaded()
    return sorted(_REGISTRY.keys())


def create_warehouse_adapter(profile: WarehouseProfile) -> BaseWarehouseAdapter:
    """Instantiate the registered adapter matching `profile.warehouse_type`."""
    _ensure_builtin_loaded()
    key = (profile.warehouse_type or "").strip().lower()
    cls = _REGISTRY.get(key)
    if not cls:
        available = ", ".join(sorted(_REGISTRY.keys())) or "(none)"
        raise KeyError(
            f"Unknown warehouse_type='{key}'. Available adapters: {available}. "
            f"Run `python tools/scaffold_warehouse.py --name {key}` to generate a new adapter."
        )
    return cls(profile)


def _ensure_builtin_loaded() -> None:
    if "xlwms" not in _REGISTRY:
        from shipper.adapters.warehouses import xlwms  # noqa: F401
    if "winit" not in _REGISTRY:
        from shipper.adapters.warehouses import winit  # noqa: F401
