from django.urls import path
from uuid6 import uuid7
from . import views

urlpatterns = [
    path('users/', views.UserListCreateView.as_view(), name='user-list'),
    path('users/<uuid:id>/',
        views.UserRetrieveUpdateDestroyView.as_view(),
        name='user-detail'),
    path('token/', views.CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('token/refresh/', views.TokenRefreshView.as_view(), name='token_refresh'),
    # path('verify', views.verify_token, name='verify_token'),
]