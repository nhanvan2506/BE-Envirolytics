def build_user_avatar_url(user, request=None):
    """Return the authenticated API endpoint for a user's avatar image."""
    if not getattr(user, "avatar_key", None):
        return None

    avatar_path = f"/api/auth/users/{user.id}/avatar/"
    if request is not None:
        return request.build_absolute_uri(avatar_path)
    return avatar_path
