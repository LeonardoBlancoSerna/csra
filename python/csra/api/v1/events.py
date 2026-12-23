"""Stable event data shared by the CSRA host and extension runtimes."""

from __future__ import annotations

from dataclasses import dataclass


EVENT_API_VERSION = "1.0"


@dataclass(frozen=True)
class AccessibleObjectSnapshot:
    """Portable snapshot of accessible properties currently supplied by CSRA.

    It contains values rather than UIA/MSAA/COM objects, so it remains safe to
    pass across the host-to-script boundary after a provider callback returns.
    Protected controls never expose their description or value.
    """

    role: str
    description: str = ""
    editable: bool = False
    protected: bool = False
    value: str = ""

    def to_mapping(self) -> dict[str, object]:
        return {
            "role": self.role,
            "description": "" if self.protected else self.description,
            "editable": self.editable,
            "protected": self.protected,
            "value": "" if self.protected else self.value,
        }


@dataclass(frozen=True)
class FocusEvent:
    """A focus transition snapshot with no provider-owned COM references.

    ``description`` is omitted for protected controls. Future event versions
    may attach a stable accessible-object handle without exposing UIA/MSAA
    implementation objects to extensions.
    """

    role: str
    editable: bool = False
    protected: bool = False
    description: str = ""

    @property
    def accessible_object(self) -> AccessibleObjectSnapshot:
        return AccessibleObjectSnapshot(
            role=self.role,
            description=self.description,
            editable=self.editable,
            protected=self.protected,
        )

    def to_mapping(self) -> dict[str, object]:
        """Return the mapping exposed through the script event interface."""
        return {
            "role": self.role,
            "editable": self.editable,
            "protected": self.protected,
            "description": "" if self.protected else self.description,
            "object": self.accessible_object.to_mapping(),
        }


@dataclass(frozen=True)
class ValueChangeEvent:
    """A safe snapshot when a focused UIA value control changes.

    The current UIA provider reports combo-box and slider values. Password
    controls are filtered by the provider before this event is constructed.
    """

    role: str
    value: str
    protected: bool = False

    def to_mapping(self) -> dict[str, object]:
        accessible_object = AccessibleObjectSnapshot(
            role=self.role,
            value=self.value,
            protected=self.protected,
        )
        return {
            "role": self.role,
            "value": "" if self.protected else self.value,
            "protected": self.protected,
            "object": accessible_object.to_mapping(),
        }
