# from django.shortcuts import render
# from rest_framework import generics
# from rest_framework.permissions import IsAuthenticated, AllowAny
# from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
# from .models import User
# from .serializers import UserSerializer, CustomTokenObtainPairSerializer
# from .permissions import IsAdmin, IsOwnerOrAdmin

# class CustomTokenObtainPairView(TokenObtainPairView):
#     serializer_class = CustomTokenObtainPairSerializer
#     permission_classes = [AllowAny]

# class UserListCreateView(generics.ListCreateAPIView):
#     queryset = User.objects.all()
#     serializer_class = UserSerializer
#     def get_permissions(self):
#             """
#             Override this method to define separate permissions for different actions:
#             - POST (Register): Allow anyone (AllowAny).
#             - GET (List users): Only allow ADMINs (IsAdmin).
#             """
#             if self.request.method == 'POST':
#                 return [AllowAny()]
#             # For other methods (like GET), require Admin privileges
#             return [IsAdmin()]

    
# class UserRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
#     queryset = User.objects.all()
#     serializer_class = UserSerializer
#     lookup_field = 'id'
#     permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
# 
from django.shortcuts import render
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, AuthenticationFailed
from .models import User
from .serializers import UserSerializer, CustomTokenObtainPairSerializer
from .permissions import IsAdmin, IsOwnerOrAdmin

class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]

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

class UserListCreateView(generics.ListCreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    def get_permissions(self):
            if self.request.method == 'POST':
                return [AllowAny()]
            return [IsAdmin()]

class UserRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    lookup_field = 'id'
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
