import os
import uuid
from datetime import datetime

from django.conf import settings
from django.db.models import Count, Exists, OuterRef, Q
from django.utils.dateparse import parse_datetime
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .audit import build_changes, build_instance_snapshot, log_audit_event
from .models import AuditLog, Attachment, Feedback, FeedbackComment, FeedbackLike
from .permissions import IsAdmin, IsAuthenticated, IsOwnerOrAdmin, is_admin_user
from .serializers import (
    AttachmentSerializer,
    AuditLogReadSerializer,
    FeedbackCommentSerializer,
    FeedbackLikeSerializer,
    FeedbackModerationSerializer,
    FeedbackSerializer,
    FeedbackSoftDeleteSerializer,
)

from .utils import (
    calculate_file_hash,
    delete_file_from_s3,
    generate_file_key,
    get_user_display_name,
    upload_file_to_s3,
)

# ============================================================================
# Pagination
# ============================================================================
class StandardResultsSetPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


# ============================================================================
# Feedback Views
# ============================================================================
class FeedbackListCreateView(generics.ListCreateAPIView):
    """
    GET: List all approved feedbacks (with pagination, filtering, sorting)
    POST: Create a new feedback (authenticated users only)
    """
    serializer_class = FeedbackSerializer
    pagination_class = StandardResultsSetPagination
    parser_classes = [MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated()]
        return []

    def get_queryset(self):
        user = self.request.user
        user_id = getattr(user, 'id', None) if user and user.is_authenticated else None
        
        if user_id:
            queryset = Feedback.objects.filter(
                Q(status='approved') | Q(author_id=user_id),
                is_deleted=False,
            )
        else:
            queryset = Feedback.objects.filter(status='approved', is_deleted=False)
        
        # Annotate with counts
        queryset = queryset.annotate(
            likes_count=Count('likes', distinct=True),
            comments_count=Count('comments', distinct=True),
        )
        
        if user_id:
            queryset = queryset.annotate(
                is_liked_by_user=Exists(
                    FeedbackLike.objects.filter(
                        feedback=OuterRef('pk'),
                        user_id=user_id
                    )
                )
            )
        
        # Filter by subject_type (category)
        subject_type = self.request.query_params.get('subject_type')
        if subject_type:
            queryset = queryset.filter(subject_type=subject_type)
        
        # Filter by author
        author_id = self.request.query_params.get('author_id')
        if author_id:
            queryset = queryset.filter(author_id=author_id)
        
        # Sorting
        sort_by = self.request.query_params.get('sort', '-created_at')
        if sort_by == 'popular':
            queryset = queryset.order_by('-likes_count', '-created_at')
        elif sort_by == 'oldest':
            queryset = queryset.order_by('created_at')
        else:  # default: newest
            queryset = queryset.order_by('-created_at')
        
        return queryset.prefetch_related('attachments', 'comments', 'likes')

    def perform_create(self, serializer):
        user = self.request.user

        if not user or not user.is_authenticated:
            raise ValidationError({'detail': 'User is not authenticated'})

        author_id = getattr(user, "id", None)
        if not author_id:
            raise ValidationError({'detail': 'User ID not found'})

        feedback = serializer.save(
            author_id=author_id,
            author_role=getattr(user, 'role', 'civilian'),
        )
        log_audit_event(
            request=self.request,
            action_code="feedback.create",
            target_entity="Feedback",
            target_id=feedback.id,
            changes_json={"after": build_instance_snapshot(feedback)},
        )


class FeedbackDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET: Retrieve a single feedback
    PUT/PATCH: Update feedback (owner or admin only)
    DELETE: Delete feedback (owner or admin only)
    """
    serializer_class = FeedbackSerializer
    lookup_field = 'id'

    def get_permissions(self):
        if self.request.method == 'GET':
            return []
        return [IsOwnerOrAdmin()]

    def get_queryset(self):
        user = self.request.user
        user_id = getattr(user, 'id', None) if user and user.is_authenticated else None

        if is_admin_user(user):
            queryset = Feedback.objects.all()
        elif user_id:
            queryset = Feedback.objects.filter(
                Q(status='approved') | Q(author_id=user_id),
                is_deleted=False,
            )
        else:
            queryset = Feedback.objects.filter(status='approved', is_deleted=False)
        
        queryset = queryset.annotate(
            likes_count=Count('likes', distinct=True),
            comments_count=Count('comments', distinct=True),
        )
        
        if user_id:
            queryset = queryset.annotate(
                is_liked_by_user=Exists(
                    FeedbackLike.objects.filter(
                        feedback=OuterRef('pk'),
                        user_id=user_id
                    )
                )
            )
        
        return queryset.prefetch_related('attachments', 'comments', 'likes')

    def perform_update(self, serializer):
        feedback = self.get_object()
        before_snapshot = build_instance_snapshot(feedback)
        updated_feedback = serializer.save()
        after_snapshot = build_instance_snapshot(updated_feedback)
        log_audit_event(
            request=self.request,
            action_code="feedback.update",
            target_entity="Feedback",
            target_id=updated_feedback.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        instance.delete()
        log_audit_event(
            request=self.request,
            action_code="feedback.delete",
            target_entity="Feedback",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


class MyFeedbackListView(generics.ListAPIView):
    """
    GET: List feedbacks created by the authenticated user
    """
    serializer_class = FeedbackSerializer
    pagination_class = StandardResultsSetPagination
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if not user or not user.is_authenticated:
            return Feedback.objects.none()

        user_id = getattr(user, 'id', None)
        if not user_id:
            return Feedback.objects.none()

        return Feedback.objects.filter(author_id=user_id, is_deleted=False).annotate(
            likes_count=Count('likes', distinct=True),
            comments_count=Count('comments', distinct=True),
            is_liked_by_user=Exists(
                FeedbackLike.objects.filter(
                    feedback=OuterRef('pk'),
                    user_id=user_id
                )
            )
        ).order_by('-created_at').prefetch_related('attachments', 'comments', 'likes')


# ============================================================================
# Moderation Views (Admin Only)
# ============================================================================
class FeedbackModerationListView(generics.ListAPIView):
    """
    GET: List all feedbacks for moderation (admin only)
    """
    serializer_class = FeedbackSerializer
    pagination_class = StandardResultsSetPagination
    permission_classes = [IsAdmin]

    def get_queryset(self):
        queryset = Feedback.objects.all()

        moderation_status = (
            self.request.query_params.get('moderation_status')
            or self.request.query_params.get('status')
        )
        if moderation_status:
            queryset = queryset.filter(status=moderation_status)

        is_deleted = self.request.query_params.get('is_deleted')
        if is_deleted is not None:
            normalized_is_deleted = is_deleted.strip().lower()
            if normalized_is_deleted in {'true', '1', 'yes'}:
                queryset = queryset.filter(is_deleted=True)
            elif normalized_is_deleted in {'false', '0', 'no'}:
                queryset = queryset.filter(is_deleted=False)

        return queryset.annotate(
            likes_count=Count('likes', distinct=True),
            comments_count=Count('comments', distinct=True),
        ).order_by('-created_at').prefetch_related('attachments', 'comments', 'likes')


class FeedbackModerationUpdateView(generics.UpdateAPIView):
    """
    PATCH: Update moderation status of a feedback (admin only)
    """
    serializer_class = FeedbackModerationSerializer
    permission_classes = [IsAdmin]
    lookup_field = 'id'
    queryset = Feedback.objects.all()

    def perform_update(self, serializer):
        from django.utils import timezone

        feedback = self.get_object()
        before_snapshot = build_instance_snapshot(feedback)
        user = self.request.user
        user_id = getattr(user, 'id', None) if user and user.is_authenticated else None
        previous_status = feedback.status

        updated_feedback = serializer.save(
            moderation_by=user_id,
            moderated_at=timezone.now(),
        )
        next_status = updated_feedback.status
        action_code = "feedback.moderate"
        if previous_status == "approved" and next_status == "hidden":
            action_code = "feedback.hide"
        elif previous_status == "hidden" and next_status == "approved":
            action_code = "feedback.unhide"

        after_snapshot = build_instance_snapshot(updated_feedback)
        log_audit_event(
            request=self.request,
            action_code=action_code,
            target_entity="Feedback",
            target_id=updated_feedback.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )


class FeedbackSoftDeleteView(APIView):
    """
    POST: Soft-delete feedback for moderation purposes (admin only)
    """
    permission_classes = [IsAdmin]

    def post(self, request, id):
        try:
            feedback = Feedback.objects.get(id=id)
        except Feedback.DoesNotExist:
            raise NotFound({'detail': 'Feedback not found'})

        serializer = FeedbackSoftDeleteSerializer(
            feedback,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)

        before_snapshot = build_instance_snapshot(feedback)
        user = request.user
        user_id = getattr(user, 'id', None) if user and user.is_authenticated else None
        deletion_reason = serializer.validated_data.get("deletion_reason")

        feedback.soft_delete(user_id)
        feedback.refresh_from_db()
        after_snapshot = build_instance_snapshot(feedback)
        changes_json = build_changes(before_snapshot, after_snapshot)
        if deletion_reason:
            changes_json["deletion_reason"] = deletion_reason

        log_audit_event(
            request=request,
            action_code="feedback.soft_delete",
            target_entity="Feedback",
            target_id=feedback.id,
            changes_json=changes_json,
        )

        response_serializer = FeedbackSerializer(feedback, context={"request": request})
        return Response(response_serializer.data, status=status.HTTP_200_OK)


# ============================================================================
# Comment Views
# ============================================================================
class FeedbackCommentListCreateView(generics.ListCreateAPIView):
    """
    GET: List all comments for a specific feedback
    POST: Create a new comment on a feedback (authenticated users only)
    """
    serializer_class = FeedbackCommentSerializer
    pagination_class = StandardResultsSetPagination

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated()]
        return []

    def get_queryset(self):
        feedback_id = self.kwargs.get('feedback_id')
        return FeedbackComment.objects.filter(
            feedback_id=feedback_id
        ).order_by('created_at')

    def perform_create(self, serializer):
        feedback_id = self.kwargs.get('feedback_id')
        
        try:
            feedback = Feedback.objects.get(id=feedback_id)
        except Feedback.DoesNotExist:
            raise NotFound({'detail': 'Feedback not found'})
        
        user = self.request.user
        if not user or not user.is_authenticated:
            raise ValidationError({'detail': 'User is not authenticated'})
            
        author_id = getattr(user, 'id', None)
        if not author_id:
            raise ValidationError({'detail': 'User ID not found'})
        
        comment = serializer.save(
            feedback=feedback,
            author_id=author_id
        )
        log_audit_event(
            request=self.request,
            action_code="feedback.comment.create",
            target_entity="FeedbackComment",
            target_id=comment.id,
            changes_json={"after": build_instance_snapshot(comment)},
        )


class FeedbackCommentDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET: Retrieve a single comment
    PUT/PATCH: Update comment (owner or admin only)
    DELETE: Delete comment (owner or admin only)
    """
    serializer_class = FeedbackCommentSerializer
    lookup_field = 'id'

    def get_permissions(self):
        if self.request.method == 'GET':
            return []
        return [IsOwnerOrAdmin()]

    def get_queryset(self):
        return FeedbackComment.objects.all()

    def perform_update(self, serializer):
        comment = self.get_object()
        before_snapshot = build_instance_snapshot(comment)
        updated_comment = serializer.save()
        after_snapshot = build_instance_snapshot(updated_comment)
        log_audit_event(
            request=self.request,
            action_code="feedback.comment.update",
            target_entity="FeedbackComment",
            target_id=updated_comment.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        instance.delete()
        log_audit_event(
            request=self.request,
            action_code="feedback.comment.delete",
            target_entity="FeedbackComment",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


# ============================================================================
# Like Views
# ============================================================================
class FeedbackLikeToggleView(APIView):
    """
    POST: Toggle like on a feedback (like if not liked, unlike if already liked)
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, feedback_id):
        user = request.user
        if not user or not user.is_authenticated:
            raise ValidationError({'detail': 'User is not authenticated'})
            
        user_id = getattr(user, 'id', None)
        if not user_id:
            raise ValidationError({'detail': 'User ID not found'})
        
        try:
            feedback = Feedback.objects.get(id=feedback_id)
        except Feedback.DoesNotExist:
            raise NotFound({'detail': 'Feedback not found'})
        
        like, created = FeedbackLike.objects.get_or_create(
            feedback=feedback,
            user_id=user_id
        )
        
        if not created:
            before_snapshot = build_instance_snapshot(like)
            like.delete()
            log_audit_event(
                request=request,
                action_code="feedback.like.remove",
                target_entity="FeedbackLike",
                target_id=before_snapshot.get("id"),
                changes_json={"before": before_snapshot},
            )
            return Response({
                'liked': False,
                'likes_count': FeedbackLike.objects.filter(feedback=feedback).count()
            }, status=status.HTTP_200_OK)

        log_audit_event(
            request=request,
            action_code="feedback.like.add",
            target_entity="FeedbackLike",
            target_id=like.id,
            changes_json={"after": build_instance_snapshot(like)},
        )
        return Response({
            'liked': True,
            'likes_count': FeedbackLike.objects.filter(feedback=feedback).count()
        }, status=status.HTTP_201_CREATED)


class FeedbackLikeListView(generics.ListAPIView):
    """
    GET: List all users who liked a specific feedback
    """
    serializer_class = FeedbackLikeSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        feedback_id = self.kwargs.get('feedback_id')
        return FeedbackLike.objects.filter(
            feedback_id=feedback_id
        ).order_by('-created_at')


# ============================================================================
# Attachment Views
# ============================================================================
def can_access_feedback_attachments(user, feedback):
    if feedback.status == 'approved':
        return True

    if not user or not getattr(user, 'is_authenticated', False):
        return False

    request_user_id = getattr(user, 'id', None)
    return str(feedback.author_id) == str(request_user_id) or is_admin_user(user)


class AttachmentUploadView(generics.ListCreateAPIView):
    """
    GET: List non-deleted attachments for a feedback when the feedback is visible
    POST: Upload an attachment for a feedback and save to MinIO S3
    """
    serializer_class = AttachmentSerializer
    pagination_class = StandardResultsSetPagination
    parser_classes = [MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated()]
        return []

    def get_feedback(self):
        feedback_id = self.kwargs.get('feedback_id')

        try:
            return Feedback.objects.get(id=feedback_id)
        except Feedback.DoesNotExist:
            raise NotFound({'detail': 'Feedback not found'})

    def get_queryset(self):
        feedback = self.get_feedback()

        if not can_access_feedback_attachments(self.request.user, feedback):
            raise PermissionDenied(
                {'detail': 'You do not have permission to view attachments for this feedback'}
            )

        return Attachment.objects.filter(
            feedback=feedback,
            is_deleted=False,
        ).order_by('-created_at')

    def create(self, request, *args, **kwargs):
        feedback = self.get_feedback()

        # 1. Verify permissions
        user = request.user
        if not user or not user.is_authenticated:
            raise PermissionDenied({'detail': 'Authentication required'})

        user_id = getattr(user, 'id', None)

        if str(feedback.author_id) != str(user_id) and not is_admin_user(user):
            raise PermissionDenied({'detail': 'You can only add attachments to your own feedback'})

        # 2. Get file from request
        file_obj = request.FILES.get('file')
        if not file_obj:
            raise ValidationError({'detail': 'No file provided'})

        # 3. Extract metadata & generate S3 key
        file_name = file_obj.name
        file_size = file_obj.size
        mime_type = file_obj.content_type
        file_hash = calculate_file_hash(file_obj)

        # Store feedback attachments directly under the feedback UUID root
        file_key = generate_file_key('feedback', feedback.id, file_name)

        # 4. Upload to MinIO S3
        try:
            upload_file_to_s3(file_obj, file_key, mime_type)
        except Exception as e:
            raise ValidationError({'detail': f'Failed to upload file to storage: {str(e)}'})

        # 5. Save metadata to Database
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        attachment = serializer.save(
            feedback=feedback,
            file_key=file_key,
            file_name=file_name,
            file_size=file_size,
            mime_type=mime_type,
            file_hash=file_hash,
            uploader_id=user_id,
            uploader_name_snapshot=get_user_display_name(user)
        )
        log_audit_event(
            request=request,
            action_code="feedback.attachment.upload",
            target_entity="Attachment",
            target_id=attachment.id,
            changes_json={"after": build_instance_snapshot(attachment)},
        )

        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)


class AttachmentDeleteView(generics.RetrieveDestroyAPIView):
    """
    GET: Retrieve a single non-deleted attachment when the parent feedback is visible
    DELETE: Delete an attachment from MinIO S3 and Database
    """
    serializer_class = AttachmentSerializer
    lookup_field = 'id'

    def get_permissions(self):
        if self.request.method == 'GET':
            return []
        return [IsOwnerOrAdmin()]

    def get_queryset(self):
        queryset = Attachment.objects.select_related('feedback')

        if self.request.method == 'GET':
            return queryset.filter(is_deleted=False)

        return queryset

    def get_object(self):
        attachment = super().get_object()

        if self.request.method == 'GET' and not can_access_feedback_attachments(
            self.request.user,
            attachment.feedback,
        ):
            raise PermissionDenied(
                {'detail': 'You do not have permission to view this attachment'}
            )

        return attachment

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        try:
            if instance.file_key:
                delete_file_from_s3(instance.file_key)
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.warning(f"Failed to delete S3 object {instance.file_key}, but proceeding to delete DB record. Error: {e}")
            pass

        instance.delete()
        log_audit_event(
            request=self.request,
            action_code="feedback.attachment.delete",
            target_entity="Attachment",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


# ============================================================================
# Health Check
# ============================================================================
class HealthCheckView(APIView):
    """
    GET: Health check endpoint
    """
    permission_classes = []

    def get(self, request):
        return Response({
            'status': 'healthy',
            'service': 'feedback-service'
        }, status=status.HTTP_200_OK)


class AuditLogListView(generics.ListAPIView):
    """Allow admins to query and filter feedback audit logs."""

    serializer_class = AuditLogReadSerializer
    permission_classes = [IsAdmin]

    def get_queryset(self):
        queryset = AuditLog.objects.all().order_by('-created_at')
        params = self.request.query_params

        actor_id = params.get('actor_id')
        if actor_id:
            queryset = queryset.filter(actor_id=actor_id)

        action_code = params.get('action_code')
        if action_code:
            queryset = queryset.filter(action_code=action_code)

        service_name = params.get('service_name')
        if service_name:
            queryset = queryset.filter(service_name=service_name)

        target_entity = params.get('target_entity')
        if target_entity:
            queryset = queryset.filter(target_entity=target_entity)

        target_id = params.get('target_id')
        if target_id:
            queryset = queryset.filter(target_id=target_id)

        created_from = params.get('created_from')
        if created_from:
            parsed_created_from = parse_datetime(created_from)
            if parsed_created_from is not None:
                queryset = queryset.filter(created_at__gte=parsed_created_from)

        created_to = params.get('created_to')
        if created_to:
            parsed_created_to = parse_datetime(created_to)
            if parsed_created_to is not None:
                queryset = queryset.filter(created_at__lte=parsed_created_to)

        return queryset
