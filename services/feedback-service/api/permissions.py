import logging

from rest_framework import permissions

logger = logging.getLogger(__name__)
CANONICAL_ADMIN_ROLE = "admin"
CANONICAL_CITIZEN_ROLE = "citizen"
CANONICAL_LOCAL_GOVERNMENT_ROLE = "localgovernment"
STORED_CITIZEN_ROLE = "civilian"
STORED_LOCAL_GOVERNMENT_ROLE = "local_government"
ROLE_ALIASES = {
    "admin": CANONICAL_ADMIN_ROLE,
    "civilian": CANONICAL_CITIZEN_ROLE,
    "citizen": CANONICAL_CITIZEN_ROLE,
    "localgovernment": CANONICAL_LOCAL_GOVERNMENT_ROLE,
    "local_government": CANONICAL_LOCAL_GOVERNMENT_ROLE,
}
STORED_ROLE_BY_CANONICAL_ROLE = {
    CANONICAL_ADMIN_ROLE: "admin",
    CANONICAL_CITIZEN_ROLE: STORED_CITIZEN_ROLE,
    CANONICAL_LOCAL_GOVERNMENT_ROLE: STORED_LOCAL_GOVERNMENT_ROLE,
}


def normalize_role_name(role):
    if role is None:
        return None
    normalized = str(role).strip().casefold()
    compact = normalized.replace("_", "")
    return ROLE_ALIASES.get(normalized) or ROLE_ALIASES.get(compact) or compact


def normalize_author_role(role):
    normalized_role = normalize_role_name(role)
    if normalized_role is None:
        return STORED_CITIZEN_ROLE
    return STORED_ROLE_BY_CANONICAL_ROLE.get(normalized_role, STORED_CITIZEN_ROLE)



def is_admin_user(user) -> bool:
    return bool(
        getattr(user, "is_authenticated", False)
        and normalize_role_name(getattr(user, "role", None)) == CANONICAL_ADMIN_ROLE
    )


OBJECT_OWNER_FIELD_NAMES = ("author_id", "uploader_id", "owner_id", "user_id")


def resolve_object_owner(obj):
    for field_name in OBJECT_OWNER_FIELD_NAMES:
        owner_id = getattr(obj, field_name, None)
        if owner_id is not None:
            return field_name, owner_id
    return None, None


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
        owner_field, obj_user_id = resolve_object_owner(obj)
        request_user_id = getattr(request.user, "id", None)

        is_owner = str(obj_user_id) == str(request_user_id)
        if not is_owner:
            logger.warning(
                f"IsOwnerOrAdmin object permission DENIED for user {user_id}: "
                f"User role: '{user_role}', Owner field: '{owner_field}', "
                f"Object owner: {obj_user_id}, Request user: {request_user_id}. "
                f"View: {view.__class__.__name__}, Method: {request.method}, "
                f"Path: {request.path}"
            )
        else:
            logger.info(
                f"IsOwnerOrAdmin object permission granted for user {user_id} "
                f"via field '{owner_field}'"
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
