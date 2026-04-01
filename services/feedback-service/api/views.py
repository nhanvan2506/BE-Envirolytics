import os
import uuid
from datetime import datetime

from django.conf import settings
from django.db.models import Count, Exists, OuterRef, Q
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Feedback, FeedbackComment, FeedbackLike, Attachment
from .permissions import IsAdmin, IsOwnerOrAdmin, IsAuthenticated
from .serializers import (
    FeedbackSerializer,
    FeedbackCommentSerializer,
    FeedbackLikeSerializer,
    AttachmentSerializer,   
    FeedbackModerationSerializer
)

from .utils import (
    calculate_file_hash, 
    generate_file_key, 
    upload_file_to_s3, 
    delete_file_from_s3,
    get_user_display_name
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
        
        # Nếu đã login: Thấy bài approved HOẶC bài do chính mình tạo (dù đang pending)
        if user_id:
            queryset = Feedback.objects.filter(Q(status='approved') | Q(author_id=user_id))
        # Nếu chưa login: Chỉ thấy bài đã được approved
        else:
            queryset = Feedback.objects.filter(status='approved')
        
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
        
        # Đảm bảo user đã đăng nhập
        if not user or not user.is_authenticated:
            raise ValidationError({'detail': 'User is not authenticated'})
            
        author_id = getattr(user, "id", None)
        if not author_id:
            raise ValidationError({'detail': 'User ID not found'})
            
        # Lưu feedback với thông tin user chuẩn xác
        serializer.save(
            author_id=author_id,
            author_role=getattr(user, 'role', 'civilian'),  # Nhớ dùng 'civilian' thường khớp models
            # Nếu model User của bạn có username/avatar thì dùng, không thì để trống
            # author_name_snapshot=getattr(user, 'username', 'Unknown'),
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
        
        queryset = Feedback.objects.annotate(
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
        
        return Feedback.objects.filter(author_id=user_id).annotate(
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
        
        # Filter by moderation status
        moderation_status = self.request.query_params.get('moderation_status')
        if moderation_status:
            queryset = queryset.filter(moderation_status=moderation_status)
        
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
        from django.utils import timezone # Nên import từ đây thay vì datetime thường
        
        user = self.request.user
        user_id = getattr(user, 'id', None) if user and user.is_authenticated else None
        
        serializer.save(
            moderated_by=user_id,
            moderated_at=timezone.now()
        )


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
        
        serializer.save(
            feedback=feedback,
            author_id=author_id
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
            like.delete()
            return Response({
                'liked': False,
                'likes_count': FeedbackLike.objects.filter(feedback=feedback).count()
            }, status=status.HTTP_200_OK)
        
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
class AttachmentUploadView(generics.CreateAPIView):
    """
    POST: Upload an attachment for a feedback and save to MinIO S3
    """
    serializer_class = AttachmentSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def create(self, request, *args, **kwargs):
        feedback_id = self.kwargs.get('feedback_id')
        
        # 1. Verify feedback
        try:
            feedback = Feedback.objects.get(id=feedback_id)
        except Feedback.DoesNotExist:
            raise NotFound({'detail': 'Feedback not found'})
        
        # 2. Verify permissions
        user = request.user
        if not user or not user.is_authenticated:
            raise PermissionDenied({'detail': 'Authentication required'})
            
        user_id = getattr(user, 'id', None)
        user_role = getattr(user, 'role', '').lower()
        
        if str(feedback.author_id) != str(user_id) and user_role != 'admin':
            raise PermissionDenied({'detail': 'You can only add attachments to your own feedback'})

        # 3. Get file from request
        file_obj = request.FILES.get('file')
        if not file_obj:
            raise ValidationError({'detail': 'No file provided'})

        # 4. Extract metadata & generate S3 key
        file_name = file_obj.name
        file_size = file_obj.size
        mime_type = file_obj.content_type
        file_hash = calculate_file_hash(file_obj)
        
        # Chú ý: truyền 'feedback' làm owner_type để phân biệt với 'campaign' trên S3
        file_key = generate_file_key('feedback', feedback.id, file_name)

        # 5. Upload to MinIO S3
        try:
            upload_file_to_s3(file_obj, file_key, mime_type)
        except Exception as e:
            raise ValidationError({'detail': f'Failed to upload file to storage: {str(e)}'})

        # 6. Save metadata to Database
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(
            feedback=feedback,
            file_key=file_key,
            file_name=file_name,
            file_size=file_size,
            mime_type=mime_type,
            file_hash=file_hash,
            uploader_id=user_id,
            uploader_name_snapshot=get_user_display_name(user)
        )

        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)


class AttachmentDeleteView(generics.DestroyAPIView):
    """
    DELETE: Delete an attachment from MinIO S3 and Database
    """
    serializer_class = AttachmentSerializer
    permission_classes = [IsOwnerOrAdmin]
    lookup_field = 'id'

    def get_queryset(self):
        return Attachment.objects.all()

    def perform_destroy(self, instance):
        # 1. Xóa file vật lý trên MinIO S3 trước
        try:
            if instance.file_key:
                delete_file_from_s3(instance.file_key)
        except Exception as e:
            # Bỏ qua lỗi S3 (ví dụ file đã bị xóa tay trên MinIO) để vẫn xóa được record trong DB
            import logging
            logger = logging.getLogger(__name__)
            logger.warning(f"Failed to delete S3 object {instance.file_key}, but proceeding to delete DB record. Error: {e}")
            pass 
        
        # 2. Xóa record trong Database
        instance.delete()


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
