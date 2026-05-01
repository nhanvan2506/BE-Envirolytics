from django.urls import path

from .monitoring import MonitoringSummaryView
from .views import activity_views, attachment_views, campaign_views, master_data_views, participation_views

urlpatterns = [
    path(
        "admin/monitoring-summary/",
        MonitoringSummaryView.as_view(),
        name="admin-monitoring-summary",
    ),
    path("master-data/", master_data_views.MasterDataListView.as_view(), name="master-data-list"),
    path(
        "admin/master-data/",
        master_data_views.AdminMasterDataListCreateView.as_view(),
        name="admin-master-data-list-create",
    ),
    path(
        "admin/master-data/<uuid:pk>/",
        master_data_views.AdminMasterDataDetailView.as_view(),
        name="admin-master-data-detail",
    ),
    # ============================================================
    # CAMPAIGN ENDPOINTS
    # ============================================================
    # List campaigns with filtering, search, and lazy loading
    # GET /api/campaign/?search=cleanup&region_id=1&categories=community&ordering=-created_at&page=1&page_size=10
    path("", campaign_views.CampaignListView.as_view(), name="campaign-list"),
    # Return current user's approved activity participation count
    # GET /api/campaign/me/participation-summary/
    path(
        "me/participation-summary/",
        participation_views.MyParticipationSummaryView.as_view(),
        name="my-participation-summary",
    ),
    # Create a new campaign (requires IsLocalGovernment permission)
    # POST /api/campaign/create/
    path(
        "create/", campaign_views.CampaignCreateView.as_view(), name="campaign-create"
    ),
    # Retrieve, update, or delete campaign.
    # GET/PATCH/PUT/DELETE /api/campaign/{campaign_id}/
    path(
        "<uuid:pk>/",
        campaign_views.CampaignRetrieveUpdateDestroyView.as_view(),
        name="campaign-detail",
    ),
    path(
        "<uuid:pk>/status/<str:target_status>/",
        campaign_views.CampaignStatusTransitionView.as_view(),
        name="campaign-status-transition",
    ),
    # ============================================================
    # ACTIVITY ENDPOINTS (nested under campaigns)
    # ============================================================
    # List activities for a specific campaign
    # GET /api/campaign/{campaign_id}/activity/
    path(
        "<uuid:pk>/activity/",
        activity_views.CampaignActivityListView.as_view(),
        name="campaign-activity-list",
    ),
    # Create a new activity for a campaign
    # POST /api/campaign/{campaign_id}/activity/create/
    path(
        "<uuid:pk>/activity/create/",
        activity_views.ActivityCreateView.as_view(),
        name="campaign-activity-create",
    ),
    # Retrieve, Update, Delete a specific activity
    # GET/PUT/DELETE /api/campaign/{campaign_id}/activity/{activity_id}/
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/",
        activity_views.CampaignActivityDetailView.as_view(),
        name="campaign-activity-detail",
    ),
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/status/<str:target_status>/",
        activity_views.ActivityStatusTransitionView.as_view(),
        name="activity-status-transition",
    ),
    # ============================================================
    # PARTICIPATION ENDPOINTS (nested under activities)
    # ============================================================
    # List participants for a specific activity
    # GET /api/campaign/{campaign_id}/activity/{activity_id}/participants/
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/participants/",
        participation_views.ActivityParticipantListView.as_view(),
        name="activity-participant-list",
    ),
    # Create participation entry (join activity)
    # POST /api/campaign/{campaign_id}/activity/{activity_id}/participants/create/
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/participants/create/",
        participation_views.ActivityParticipantCreateView.as_view(),
        name="activity-participant-create",
    ),
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/participants/me/cancel/",
        participation_views.ActivityParticipantSelfCancelView.as_view(),
        name="activity-participant-self-cancel",
    ),
    # Check if user joined activity
    # GET /api/campaign/{campaign_id}/activity/{activity_id}/check-joined/
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/check-joined/",
        participation_views.ActivityParticipantCheckJoinedView.as_view(),
        name="activity-participant-check-joined",
    ),
    # Retrieve, Update, Delete a specific participant (owner/admin only)
    # GET/PUT/DELETE /api/campaign/{campaign_id}/activity/{activity_id}/participants/{participant_id}/
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/participants/<uuid:participant_pk>/",
        participation_views.ActivityParticipantRetrieveUpdateDestroyView.as_view(),
        name="activity-participant-update-destroy",
    ),
    # Retrieve participant details (read-only, anyone can access)
    # GET /api/campaign/{campaign_id}/activity/{activity_id}/participants/{participant_id}/detail/
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/participants/<uuid:participant_pk>/detail/",
        participation_views.ActivityParticipantDetailView.as_view(),
        name="activity-participant-detail",
    ),
    path(
        "<uuid:pk>/activity/<uuid:activity_pk>/participants/<uuid:participant_pk>/<str:target_status>/",
        participation_views.ActivityParticipantApprovalView.as_view(),
        name="activity-participant-approval",
    ),
    # ============================================================
    # ATTACHMENT ENDPOINTS
    # ============================================================
    # Upload a new attachment
    # POST /api/campaign/attachments/upload/
    # Body: multipart/form-data with file, owner_type, owner_id
    path(
        "attachments/upload/",
        attachment_views.AttachmentUploadView.as_view(),
        name="attachment-upload",
    ),
    # List attachments by query params
    # GET /api/campaign/attachments/?owner_type=campaign&owner_id=<uuid>
    path(
        "attachments/",
        attachment_views.AttachmentListView.as_view(),
        name="attachment-list",
    ),
    # Retrieve a single attachment
    # GET /api/campaign/attachments/<uuid>/
    path(
        "attachments/<uuid:id>/",
        attachment_views.AttachmentDetailView.as_view(),
        name="attachment-detail",
    ),
    # Get authorized attachment download URL
    # GET /api/campaign/attachments/<uuid>/download/
    path(
        "attachments/<uuid:id>/download/",
        attachment_views.AttachmentDownloadView.as_view(),
        name="attachment-download",
    ),
    # Soft-delete an attachment
    # DELETE or PATCH /api/campaign/attachments/<uuid>/delete/
    path(
        "attachments/<uuid:id>/delete/",
        attachment_views.AttachmentDeleteView.as_view(),
        name="attachment-delete",
    ),
    # List attachments for a campaign (nested URL)
    # GET /api/campaign/<uuid>/attachments/
    path(
        "<uuid:owner_id>/attachments/",
        attachment_views.AttachmentsByOwnerView.as_view(),
        {"owner_type": "campaign"},
        name="campaign-attachments",
    ),
    # List attachments for an activity (nested URL)
    # GET /api/campaign/<uuid>/activity/<uuid>/attachments/
    path(
        "<uuid:pk>/activity/<uuid:owner_id>/attachments/",
        attachment_views.AttachmentsByOwnerView.as_view(),
        {"owner_type": "activity"},
        name="activity-attachments",
    ),
    path(
        "audit-logs/",
        campaign_views.AuditLogListView.as_view(),
        name="audit-log-list",
    ),
]
