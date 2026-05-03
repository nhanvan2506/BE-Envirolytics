from rest_framework import permissions


CANONICAL_ADMIN_ROLE = "admin"


def normalize_role_name(role):
    if role is None:
        return None
    return str(role).strip().casefold()


def is_admin_user(user) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and normalize_role_name(getattr(user, "role", None)) == CANONICAL_ADMIN_ROLE
    )


class IsAdmin(permissions.BasePermission):
    """Allow access only to authenticated users with the canonical admin role."""

    def has_permission(self, request, view):
        return is_admin_user(getattr(request, "user", None))


class IsLocalGovernment(permissions.BasePermission):
    """
    Allows access only to users with the 'LocalGovernment' role.
    """

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role == "LocalGovernment"


class IsOwnerOrAdmin(permissions.BasePermission):
    """
    Object-level permission:
    - Admin: Grants full access to any user record.
    - Regular User: Can only view or edit their own account.
    """

    def has_permission(self, request, view):
        return bool(getattr(request.user, "is_authenticated", False))

    def has_object_permission(self, request, view, obj):
        if is_admin_user(getattr(request, "user", None)):
            return True

        return obj == request.user