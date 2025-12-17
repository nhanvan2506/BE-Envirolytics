from datetime import timedelta

from django.conf import settings
from django.shortcuts import render
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .models import User
from .permissions import IsAdmin, IsOwnerOrAdmin
from .serializers import CustomTokenObtainPairSerializer, UserSerializer


class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        """
        Override post method to set JWT tokens as HTTP-only cookies.
        """
        response = super().post(request, *args, **kwargs)

        if response.status_code == 200:
            access_token = response.data.get("access")
            refresh_token = response.data.get("refresh")
            user_id = response.data.get("id")  # Extract from response.data
            first_name = response.data.get("first_name")  # Extract from response.data

            # Set access token cookie (HTTP-only, short-lived)
            response.set_cookie(
                key="access_token",
                value=access_token,
                max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
                httponly=True,
                secure=not settings.DEBUG,
                samesite="Lax",
            )

            # Set refresh token cookie (HTTP-only, long-lived)
            response.set_cookie(
                key="refresh_token",
                value=refresh_token,
                max_age=settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds(),
                httponly=True,
                secure=not settings.DEBUG,
                samesite="Lax",
            )

            # Set user ID cookie (NOT HTTP-only, so FE can read it)
            if user_id:
                response.set_cookie(
                    key="user_id",
                    value=str(user_id),
                    max_age=settings.SIMPLE_JWT[
                        "ACCESS_TOKEN_LIFETIME"
                    ].total_seconds(),
                    httponly=False,
                    secure=not settings.DEBUG,
                    samesite="Lax",
                )

            # Set first name cookie (NOT HTTP-only, so FE can read it)
            if first_name:
                response.set_cookie(
                    key="first_name",
                    value=first_name,
                    max_age=settings.SIMPLE_JWT[
                        "ACCESS_TOKEN_LIFETIME"
                    ].total_seconds(),
                    httponly=False,
                    secure=not settings.DEBUG,
                    samesite="Lax",
                )

        return response


class CookieTokenRefreshView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []  # optional: avoid auth on refresh

    def post(self, request: Request, *args, **kwargs) -> Response:
        refresh_token = request.COOKIES.get("refresh_token")
        if not refresh_token:
            return Response(
                {"detail": "Refresh token missing"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = TokenRefreshSerializer(data={"refresh": refresh_token})

        if not serializer.is_valid():
            # optional: clear cookies to stop infinite refresh loops
            resp = Response(
                {
                    "detail": "Refresh token invalid or expired",
                    "errors": serializer.errors,
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )
            resp.delete_cookie("access_token", samesite="Lax")
            resp.delete_cookie("refresh_token", samesite="Lax")
            return resp

        access_token = serializer.validated_data["access"]
        new_refresh = serializer.validated_data.get(
            "refresh"
        )  # exists when ROTATE_REFRESH_TOKENS=True

        resp = Response({"detail": "ok"}, status=status.HTTP_200_OK)

        resp.set_cookie(
            key="access_token",
            value=access_token,
            max_age=settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"].total_seconds(),
            httponly=True,
            secure=not settings.DEBUG,
            samesite="Lax",
            path="/",
        )

        if new_refresh:
            resp.set_cookie(
                key="refresh_token",
                value=new_refresh,
                max_age=settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds(),
                httponly=True,
                secure=not settings.DEBUG,
                samesite="Lax",
                path="/",
            )

        return resp


@api_view(["POST"])
@permission_classes([AllowAny])
def logout(request):
    """
    Logout endpoint that clears JWT cookies.
    """
    response = Response(
        {"detail": "Successfully logged out"}, status=status.HTTP_200_OK
    )

    # Clear cookies
    response.delete_cookie("access_token", samesite="Lax")
    response.delete_cookie("refresh_token", samesite="Lax")
    response.delete_cookie("user_id", samesite="Lax")
    response.delete_cookie("first_name", samesite="Lax")

    return response


# @api_view(['GET'])
# @permission_classes([IsAuthenticated])
# def verify_token(request):
#     """
#     Endpoint for Nginx to verify JWT tokens.
#     Returns 200 if valid, 401 if invalid.
#     """
#     return Response({
#         'user_id': str(request.user.id),
#         'username': request.user.username,
#         'role': request.user.role,
#         'status': request.user.status,
#     }, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([AllowAny])
def logout(request):
    """
    Logout endpoint that clears JWT cookies.
    """
    response = Response(
        {"detail": "Successfully logged out"}, status=status.HTTP_200_OK
    )

    # Clear cookies
    response.delete_cookie("access_token", samesite="Lax")
    response.delete_cookie("refresh_token", samesite="Lax")

    return response


class UserListCreateView(generics.ListCreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [AllowAny()]
        return [IsAdmin()]


class UserRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    lookup_field = "id"
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_name(request, user_id):
    """
    GET endpoint to retrieve a user's name by their ID.
    Only authenticated users can access this endpoint.

    Returns:
        - first_name: User's first name
        - last_name: User's last name
        - username: User's username
    """
    try:
        user = User.objects.get(id=user_id)
        return Response(
            {
                "id": str(user.id),
                "first_name": user.first_name,
                "last_name": user.last_name,
                "email": user.email,
            },
            status=status.HTTP_200_OK,
        )
    except User.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
