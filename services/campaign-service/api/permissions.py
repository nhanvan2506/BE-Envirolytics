from rest_framework import permissions

class IsAdmin(permissions.BasePermission):
    """
    Allows access only to users with the 'ADMIN' role.
    """
    def has_permission(self, request, view):
        # Check if user is authenticated AND has the ADMIN role
        return request.user.is_authenticated and request.user.role == 'ADMIN'

class IsLocalGovernment(permissions.BasePermission):
    """
    Allows access only to users with the 'LocalGovernment' role.
    """
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role == 'LocalGovernment'

class IsOwner(permissions.BasePermission):
    """
    Allows access only to users with the 'Owner' role.
    """
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role == 'Owner'

class IsOwnerOrAdmin(permissions.BasePermission):
    """
    Object-level permission:
    - ADMIN: Grants full access (can view/edit/delete any user).
    - Regular User: Can only view/edit their own account (obj == request.user).
    """
    def has_object_permission(self, request, view, obj):
        # Admin can do anything
        if request.user.role == 'ADMIN':
            return True
        
        # If not admin, check if the requesting user is the owner of the account
        return obj == request.user