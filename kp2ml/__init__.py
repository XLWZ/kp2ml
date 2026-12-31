"""kp2ml: KittyPatcher / KittyEcosystem v1 -> CoT ModLoader hybrid compiler."""

from __future__ import annotations

__version__ = "1.0.0"

from .models import (
    ALL_DIRECTIVES,
    ALL_GUARD_KINDS,
    BlacklistReason,
    CanonicalIndex,
    CanonicalModule,
    CanonicalPassage,
    ClassifiedDirective,
    Directive,
    EmittedPackage,
    GuardClause,
    KittyEncodeError,
    LocationMatch,
    ModMetadata,
    ParsedMod,
    RouteDResult,
    RouteStrategy,
    RuntimeOperation,
    Tier,
    TopoOrderResult,
)

__all__ = [
    "__version__",
    "ALL_DIRECTIVES",
    "ALL_GUARD_KINDS",
    "BlacklistReason",
    "CanonicalIndex",
    "CanonicalModule",
    "CanonicalPassage",
    "ClassifiedDirective",
    "Directive",
    "EmittedPackage",
    "GuardClause",
    "KittyEncodeError",
    "LocationMatch",
    "ModMetadata",
    "ParsedMod",
    "RouteDResult",
    "RouteStrategy",
    "RuntimeOperation",
    "Tier",
    "TopoOrderResult",
]
