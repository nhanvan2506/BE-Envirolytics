import logging

from rest_framework import permissions

logger = logging.getLogger(__name__)
CANONICAL_ADMIN_ROLE = "admin"


def normalize_role_name(role):
    if role is None:
        return None
    return str(role).strip().casefold()


class IsAdmin(permissions.BasePermission):
    """Allow access only to authenticated users with the canonical admin role."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user:
            logger.warning(
                "IsAdmin permission denied: No user attached to request. View: %s",
                view.__class__.__name__,
            )
            return False

        user_id = getattr(user, "id", "unknown")
        if not getattr(user, "is_authenticated", False):
            logger.warning(
                "IsAdmin permission denied: User not authenticated. User ID: %s, View: %s",
                user_id,
                view.__class__.__name__,
            )
            return False

        role = normalize_role_name(getattr(user, "role", None))
        if role != CANONICAL_ADMIN_ROLE:
            logger.warning(
                "IsAdmin permission denied for user %s: required role '%s', got '%s'. View: %s, Method: %s, Path: %s",
                user_id,
                CANONICAL_ADMIN_ROLE,
                getattr(user, "role", None),
                view.__class__.__name__,
                request.method,
                request.path,
            )
            return False

        logger.info("IsAdmin permission granted for user %s", user_id)
        return True
