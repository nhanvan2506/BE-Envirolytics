import logging

from rest_framework import permissions

logger = logging.getLogger(__name__)
CANONICAL_ADMIN_ROLE = "admin"
CANONICAL_CITIZEN_ROLE = "citizen"
CANONICAL_LOCAL_GOVERNMENT_ROLE = "localgovernment"
CANONICAL_SERVICE_ROLE = "service"
ROLE_ALIASES = {
    "admin": CANONICAL_ADMIN_ROLE,
    "civilian": CANONICAL_CITIZEN_ROLE,
    "citizen": CANONICAL_CITIZEN_ROLE,
    "localgovernment": CANONICAL_LOCAL_GOVERNMENT_ROLE,
    "local_government": CANONICAL_LOCAL_GOVERNMENT_ROLE,
    "service": CANONICAL_SERVICE_ROLE,
}


def normalize_role_name(role):
    if role is None:
        return None
    normalized = str(role).strip().casefold()
    compact = normalized.replace("_", "")
    return ROLE_ALIASES.get(normalized) or ROLE_ALIASES.get(compact) or compact


def is_admin_user(user) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and normalize_role_name(getattr(user, "role", None)) == CANONICAL_ADMIN_ROLE
    )


def is_local_government_user(user) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and normalize_role_name(getattr(user, "role", None))
        == CANONICAL_LOCAL_GOVERNMENT_ROLE
    )


def is_service_user(user) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and getattr(user, "is_service", False)
        and normalize_role_name(getattr(user, "role", None)) == CANONICAL_SERVICE_ROLE
    )


class IsAPIKeyOrAuthenticated(permissions.BasePermission):
    """Allow access to authenticated JWT or API-key users."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(user and getattr(user, "is_authenticated", False))


class IsAdminOrService(permissions.BasePermission):
    """Allow unsafe writes only to admins or service API-key users."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(is_admin_user(user) or is_service_user(user))


class IsAuthenticatedReadAdminOrServiceWrite(permissions.BasePermission):
    """Require authenticated reads and admin/service permissions for writes."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if request.method in permissions.SAFE_METHODS:
            return bool(user and getattr(user, "is_authenticated", False))
        return bool(is_admin_user(user) or is_service_user(user))


class IsWeatherIngestionActor(permissions.BasePermission):
    """Allow ingestion to service API keys, admins, or local government users."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(is_service_user(user) or is_admin_user(user) or is_local_government_user(user))

class IsAdmin(permissions.BasePermission):
    """Allow access only to authenticated users with the canonical admin role."""

    def has_permission(self, request, view):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsAdmin permission denied: No user in request. View: {view.__class__.__name__}"
            )
            return False

        user_id = getattr(request.user, "id", "unknown")
        if not getattr(request.user, "is_authenticated", False):
            logger.warning(
                f"IsAdmin permission denied: User not authenticated. "
                f"User ID: {user_id}, View: {view.__class__.__name__}"
            )
            return False

        if not is_admin_user(request.user):
            role = getattr(request.user, "role", None)
            logger.warning(
                f"IsAdmin permission DENIED for user {user_id}: "
                f"Required canonical role: '{CANONICAL_ADMIN_ROLE}', Got role: '{role}'. "
                f"View: {view.__class__.__name__}, Method: {request.method}, "
                f"Path: {request.path}"
            )
            return False

        logger.info(f"IsAdmin permission granted for user {user_id}")
        return True


class IsLocalGovernment(permissions.BasePermission):
    """
    Allows access only to users with the 'LocalGovernment' role.
    """

    def has_permission(self, request, view):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsLocalGovernment permission denied: No user in request. "
                f"View: {view.__class__.__name__}"
            )
            return False

        is_authenticated = getattr(request.user, "is_authenticated", False)
        role = getattr(request.user, "role", None)
        user_id = getattr(request.user, "id", "unknown")

        if not is_authenticated:
            logger.warning(
                f"IsLocalGovernment permission denied: User not authenticated. "
                f"User ID: {user_id}, View: {view.__class__.__name__}"
            )
            return False

        if normalize_role_name(role) != CANONICAL_LOCAL_GOVERNMENT_ROLE:
            logger.warning(
                f"IsLocalGovernment permission DENIED for user {user_id}: "
                f"Required role: 'LocalGovernment', Got role: '{role}'. "
                f"View: {view.__class__.__name__}, Method: {request.method}, "
                f"Path: {request.path}"
            )
            return False

        logger.info(f"IsLocalGovernment permission granted for user {user_id}")
        return True


class IsOwner(permissions.BasePermission):
    """
    Allows access only to users with the 'Owner' role.
    """

    def has_permission(self, request, view):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsOwner permission denied: No user in request. "
                f"View: {view.__class__.__name__}"
            )
            return False

        is_authenticated = getattr(request.user, "is_authenticated", False)
        role = getattr(request.user, "role", None)
        user_id = getattr(request.user, "id", "unknown")

        if not is_authenticated:
            logger.warning(
                f"IsOwner permission denied: User not authenticated. "
                f"User ID: {user_id}, View: {view.__class__.__name__}"
            )
            return False

        if role != "Owner":
            logger.warning(
                f"IsOwner permission DENIED for user {user_id}: "
                f"Required role: 'Owner', Got role: '{role}'. "
                f"View: {view.__class__.__name__}, Method: {request.method}, "
                f"Path: {request.path}"
            )
            return False

        logger.info(f"IsOwner permission granted for user {user_id}")
        return True


class IsCivilian(permissions.BasePermission):
    """
    Allows access only to users with the 'Civilian' role.
    """

    def has_permission(self, request, view):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsCivilian permission denied: No user in request. "
                f"View: {view.__class__.__name__}"
            )
            return False

        is_authenticated = getattr(request.user, "is_authenticated", False)
        role = getattr(request.user, "role", None)
        user_id = getattr(request.user, "id", "unknown")

        if not is_authenticated:
            logger.warning(
                f"IsCivilian permission denied: User not authenticated. "
                f"User ID: {user_id}, View: {view.__class__.__name__}"
            )
            return False

        if normalize_role_name(role) != CANONICAL_CITIZEN_ROLE:
            logger.warning(
                f"IsCivilian permission DENIED for user {user_id}: "
                f"Required role: 'Civilian', Got role: '{role}'. "
                f"View: {view.__class__.__name__}, Method: {request.method}, "
                f"Path: {request.path}"
            )
            return False

        logger.info(f"IsCivilian permission granted for user {user_id}")
        return True


class IsOwnerOrAdmin(permissions.BasePermission):
    """
    Object-level permission:
    - Admin: Grants full access (can view/edit/delete any object).
    - Owner: Can only view/edit/delete their own objects.
    """

    def has_permission(self, request, view):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsOwnerOrAdmin permission denied: No user in request. "
                f"View: {view.__class__.__name__}"
            )
            return False

        is_authenticated = getattr(request.user, "is_authenticated", False)
        user_id = getattr(request.user, "id", "unknown")

        if not is_authenticated:
            logger.warning(
                f"IsOwnerOrAdmin permission denied: User not authenticated. "
                f"User ID: {user_id}, View: {view.__class__.__name__}"
            )
            return False

        logger.info(f"IsOwnerOrAdmin permission granted for user {user_id}")
        return True

    def has_object_permission(self, request, view, obj):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsOwnerOrAdmin object permission denied: No user in request. "
                f"View: {view.__class__.__name__}"
            )
            return False

        user_role = getattr(request.user, "role", None)
        user_id = getattr(request.user, "id", "unknown")

        # Admin can do anything
        if is_admin_user(request.user):
            logger.info(
                f"IsOwnerOrAdmin object permission granted for admin user {user_id}"
            )
            return True

        # For other roles, check if the requesting user is the owner
        obj_user_id = getattr(obj, "owner_id", None) or getattr(obj, "user_id", None)
        request_user_id = getattr(request.user, "id", None)

        is_owner = obj_user_id == request_user_id
        if not is_owner:
            logger.warning(
                f"IsOwnerOrAdmin object permission DENIED for user {user_id}: "
                f"User role: '{user_role}', Object owner: {obj_user_id}, "
                f"Request user: {request_user_id}. "
                f"View: {view.__class__.__name__}, Method: {request.method}, "
                f"Path: {request.path}"
            )
        else:
            logger.info(
                f"IsOwnerOrAdmin object permission granted for user {user_id} "
                f"(owner of object)"
            )

        return is_owner


class IsAuthenticated(permissions.BasePermission):
    """
    Allows access only to authenticated users.
    """

    def has_permission(self, request, view):
        if not hasattr(request, "user") or not request.user:
            logger.warning(
                f"IsAuthenticated permission denied: No user in request. "
                f"View: {view.__class__.__name__}"
            )
            return False

        is_authenticated = getattr(request.user, "is_authenticated", False)
        user_id = getattr(request.user, "id", "unknown")

        if not is_authenticated:
            logger.warning(
                f"IsAuthenticated permission denied: User not authenticated. "
                f"User ID: {user_id}, View: {view.__class__.__name__}"
            )
            return False

        logger.info(f"IsAuthenticated permission granted for user {user_id}")
        return True
