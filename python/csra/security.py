from typing import Optional

from csra.localization import _


def protected_field_announcement(privacy_mode: bool) -> Optional[str]:
    """Returns only a generic notice and never text provided by UI Automation."""
    if privacy_mode:
        return None
    return _("protected field")
