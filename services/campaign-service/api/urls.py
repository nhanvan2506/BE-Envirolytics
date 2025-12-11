from django.urls import path
from uuid6 import uuid7
from . import views

urlpatterns = [
    path('campaigns/', views.CampaignListView.as_view(), name='campaign-list'),
    path('campaigns/create/', views.CampaignCreateView.as_view(), name='campaign-create'), 
    path('campaigns/<uuid:pk>/', views.CampaignDetailView.as_view(), name='campaign-detail'),
    path('campaigns/<uuid:pk>/activities/', views.CampaignActivityListView.as_view(), name='campaign-activity-list'),
    path('campaigns/<uuid:pk>/activities/<uuid:activity_pk>/', views.CampaignActivityDetailView.as_view(), name='campaign-activity-detail'),
    path('campaigns/<uuid:pk>/activities/<uuid:activity_pk>/participants/', views.ActivityParticipantListView.as_view(), name='activity-participant-list'),
    path('campaigns/<uuid:pk>/activities/<uuid:activity_pk>/participants/create/', views.ActivityParticipantCreateView.as_view(), name='activity-participant-create'),
    path('campaigns/<uuid:pk>/activities/<uuid:activity_pk>/participants/<uuid:participant_pk>/', views.ActivityParticipantRetrieveUpdateDestroyView.as_view(), name='activity-participant-detail'),
    path('campaigns/<uuid:pk>/activities/<uuid:activity_pk>/participants/<uuid:participant_pk>/detail/', views.ActivityParticipantDetailView.as_view(), name='activity-participant-detail'),
]