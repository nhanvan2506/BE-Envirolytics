from django.urls import path
from .views import (
    # Feedback
    FeedbackListCreateView,
    FeedbackDetailView,
    MyFeedbackListView,
    # Moderation
    FeedbackModerationListView,
    FeedbackModerationUpdateView,
    # Comments
    FeedbackCommentListCreateView,
    FeedbackCommentDetailView,
    # Likes
    FeedbackLikeToggleView,
    FeedbackLikeListView,
    # Attachments
    AttachmentUploadView,
    AttachmentDeleteView,
    # Health
    HealthCheckView,
)

urlpatterns = [
    # Health check
    path('health/', HealthCheckView.as_view(), name='health-check'),
    
    # Feedback CRUD
    path('', FeedbackListCreateView.as_view(), name='feedback-list-create'),
    path('me/', MyFeedbackListView.as_view(), name='my-feedbacks'),
    path('<uuid:id>/', FeedbackDetailView.as_view(), name='feedback-detail'),
    
    # Moderation (admin only)
    path('moderation/', FeedbackModerationListView.as_view(), name='moderation-list'),
    path('moderation/<uuid:id>/', FeedbackModerationUpdateView.as_view(), name='moderation-update'),
    
    # Comments
    path('<uuid:feedback_id>/comments/', FeedbackCommentListCreateView.as_view(), name='comment-list-create'),
    path('comments/<uuid:id>/', FeedbackCommentDetailView.as_view(), name='comment-detail'),
    
    # Likes
    path('<uuid:feedback_id>/like/', FeedbackLikeToggleView.as_view(), name='feedback-like-toggle'),
    path('<uuid:feedback_id>/likes/', FeedbackLikeListView.as_view(), name='feedback-like-list'),
    
    # Attachments
    path('<uuid:feedback_id>/attachments/', AttachmentUploadView.as_view(), name='attachment-upload'),
    path('attachments/<uuid:id>/', AttachmentDeleteView.as_view(), name='attachment-delete'),
]
