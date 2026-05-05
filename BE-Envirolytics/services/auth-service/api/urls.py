from django.urls import path
from uuid6 import uuid7

from . import views

urlpatterns = [
    # Endpoint to list all users (GET) or register a new user (POST)
    path("users/",
         views.UserListCreateView.as_view(),
         name="user-list"),

    # Endpoint to retrieve, update, or delete a specific user identified by their UUID
    path(
        "users/<uuid:id>/",
        views.UserRetrieveUpdateDestroyView.as_view(),
        name="user-detail",
    ),

    # Endpoint to obtain JWT access and refresh tokens (Login)
    path("token/", views.CustomTokenObtainPairView.as_view(), name="token_obtain_pair"),

    # Endpoint to refresh the access token using the refresh token (likely stored in a cookie)
    path(
        "token/refresh/", views.CookieTokenRefreshView.as_view(), name="token_refresh"
    ),

    # Endpoint to log out the user (invalidate session or cookies)
    path("logout/", views.logout, name="logout"),

    # Optional: Endpoint to verify if a token is valid (currently disabled)
    # path('verify', views.verify_token, name='verify_token'),
 
    # Endpoint to get user's name by ID (authenticated)
    path(
        "users/<uuid:user_id>/name/",
        views.get_user_name,
        name="user-name",
    ),

]
