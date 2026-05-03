from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
import importlib
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import clear_url_caches, reverse
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from api.audit import build_instance_snapshot, get_client_ip, log_audit_event
from api.authentication import MicroserviceJWTAuthentication
from api.models import AuditEventOutbox, AuditLog, Attachment, Feedback, FeedbackComment, FeedbackLike
from api.monitoring import MonitoringSummaryView, _get_database_dependency, _get_object_storage_dependency
from api.permissions import IsAdmin, IsOwnerOrAdmin, normalize_author_role
from api.serializers import FeedbackModerationSerializer, FeedbackSerializer
from api.utils import (
    calculate_file_hash,
    generate_file_key,
    generate_presigned_download_url,
    validate_attachment_file,
)
import apps.settings as feedback_settings


PRESIGNED_URL = "https://storage.example/download?X-Amz-Signature=test"
PUBLIC_PRESIGNED_URL = "http://localhost:9000/feedback-tests/photo.jpg?X-Amz-Signature=test"


def build_user(*, user_id=None, role="Civilian", **attrs):
    resolved_id = user_id or uuid4()
    defaults = {
        "id": resolved_id,
        "pk": resolved_id,
        "role": role,
        "is_authenticated": True,
        "is_active": True,
        "first_name": "Test",
        "last_name": "User",
        "username": "test-user",
        "email": "test@example.com",
    }
    defaults.update(attrs)
    return SimpleNamespace(**defaults)


def create_feedback(*, author_id=None, status="approved", subject_type="hazard", text="Feedback text", **attrs):
    defaults = {
        "author_id": author_id or uuid4(),
        "author_role": "civilian",
        "subject_type": subject_type,
        "text": text,
        "status": status,
        "location_code": 1,
    }
    defaults.update(attrs)
    return Feedback.objects.create(**defaults)


def create_attachment(*, feedback, uploader_id=None, file_name="photo.jpg", is_deleted=False, **attrs):
    defaults = {
        "feedback": feedback,
        "file_key": f"{feedback.id}/{file_name}",
        "file_name": file_name,
        "file_size": 128,
        "mime_type": "image/jpeg",
        "file_hash": "test-hash",
        "uploader_id": uploader_id or feedback.author_id,
        "uploader_name_snapshot": "Test User",
        "is_deleted": is_deleted,
    }
    if is_deleted:
        defaults.update({"deleted_at": timezone.now(), "deleted_by_id": defaults["uploader_id"]})
    defaults.update(attrs)
    return Attachment.objects.create(**defaults)


def authenticated_response(factory, view, method, url, user, *, data=None, format=None, view_kwargs=None, query=None):
    request_builder = getattr(factory, method)
    request_data = data if data is not None else query
    if request_data is None:
        request = request_builder(url)
    elif format is None:
        request = request_builder(url, request_data)
    else:
        request = request_builder(url, request_data, format=format)
    force_authenticate(request, user=user)
    response = view(request, **(view_kwargs or {}))
    if isinstance(response, Response):
        response.render()
    return response


@contextmanager
def execute_on_commit_callbacks():
    callbacks = []
    with patch("api.audit.transaction.on_commit", side_effect=lambda callback: callbacks.append(callback)):
        yield
    for callback in callbacks:
        callback()


class FeedbackModelConstraintTests(TestCase):
    def setUp(self):
        self.user_id = uuid4()
        self.feedback = create_feedback(author_id=self.user_id, status="approved")

    def test_feedback_soft_delete_populates_metadata_without_hard_delete(self):
        self.feedback.soft_delete(self.user_id, deletion_reason="duplicate report")

        self.feedback.refresh_from_db()
        self.assertTrue(self.feedback.is_deleted)
        self.assertIsNotNone(self.feedback.deleted_at)
        self.assertEqual(self.feedback.deleted_by_id, self.user_id)
        self.assertEqual(self.feedback.deletion_reason, "duplicate report")
        self.assertTrue(Feedback.objects.filter(id=self.feedback.id).exists())

    def test_feedback_soft_delete_requires_actor(self):
        with self.assertRaisesMessage(ValueError, "deleting user id is required"):
            self.feedback.soft_delete(None)

    def test_feedback_soft_delete_metadata_constraint_rejects_partial_state(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                create_feedback(
                    author_id=self.user_id,
                    status="pending",
                    is_deleted=True,
                    deleted_by_id=self.user_id,
                    deleted_at=None,
                )

    def test_comment_soft_delete_hides_record_without_deleting_it(self):
        comment = FeedbackComment.objects.create(
            feedback=self.feedback,
            author_id=self.user_id,
            text="Visible comment",
        )

        comment.soft_delete(self.user_id)

        comment.refresh_from_db()
        self.assertTrue(comment.is_deleted)
        self.assertEqual(comment.deleted_by_id, self.user_id)
        self.assertTrue(FeedbackComment.objects.filter(id=comment.id).exists())

    def test_like_allows_relike_after_soft_delete_but_blocks_duplicate_active_like(self):
        first_like = FeedbackLike.objects.create(feedback=self.feedback, user_id=self.user_id)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FeedbackLike.objects.create(feedback=self.feedback, user_id=self.user_id)

        first_like.soft_delete(self.user_id)
        second_like = FeedbackLike.objects.create(feedback=self.feedback, user_id=self.user_id)

        self.assertNotEqual(first_like.id, second_like.id)
        self.assertEqual(
            FeedbackLike.objects.filter(feedback=self.feedback, user_id=self.user_id, is_deleted=False).count(),
            1,
        )

    def test_audit_log_is_application_layer_immutable(self):
        audit = AuditLog.objects.create(
            actor_id=self.user_id,
            action_code="feedback.test",
            target_entity="Feedback",
            target_id=str(self.feedback.id),
            changes_json={},
        )

        audit.action_code = "feedback.changed"
        with self.assertRaises(TypeError):
            audit.save()
        with self.assertRaises(TypeError):
            audit.delete()
        with self.assertRaises(TypeError):
            AuditLog.objects.filter(id=audit.id).update(action_code="feedback.changed")


class FeedbackAttachmentUrlTests(TestCase):
    @patch("api.utils.get_s3_client")
    def test_presigned_download_url_uses_external_minio_endpoint(self, mock_get_s3_client):
        mock_get_s3_client.return_value.generate_presigned_url.return_value = PUBLIC_PRESIGNED_URL

        url = cast(str, generate_presigned_download_url("attachments/photo.jpg", filename="photo.jpg"))

        self.assertEqual(url, PUBLIC_PRESIGNED_URL)
        self.assertIn("localhost:9000", url)
        self.assertNotIn("minio:9000", url)
        mock_get_s3_client.assert_called_once_with(endpoint_url="http://localhost:9000")


class FeedbackSerializerValidationTests(TestCase):
    def setUp(self):
        self.user = build_user(role="Citizen")
        self.request = APIRequestFactory().post("/api/feedback/")
        force_authenticate(self.request, user=self.user)

    def test_feedback_serializer_trims_text_and_normalizes_author_role(self):
        serializer = FeedbackSerializer(
            data={"subject_type": "hazard", "location_code": 10, "text": "  flood report  "},
            context={},
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
        feedback = serializer.save(author_id=self.user.id, author_role=normalize_author_role(self.user.role))

        self.assertEqual(feedback.text, "flood report")
        self.assertEqual(feedback.author_id, self.user.id)
        self.assertEqual(feedback.author_role, "civilian")
        self.assertEqual(normalize_author_role("Local_Government"), "local_government")

    def test_feedback_serializer_rejects_blank_and_oversized_text(self):
        blank_serializer = FeedbackSerializer(
            data={"subject_type": "hazard", "location_code": 10, "text": "   "},
            context={"request": self.request},
        )
        oversized_serializer = FeedbackSerializer(
            data={"subject_type": "hazard", "location_code": 10, "text": "x" * 2001},
            context={"request": self.request},
        )

        self.assertFalse(blank_serializer.is_valid())
        self.assertIn("text", blank_serializer.errors)
        self.assertFalse(oversized_serializer.is_valid())
        self.assertIn("text", oversized_serializer.errors)

    def test_moderation_serializer_enforces_allowed_transitions_and_reason(self):
        feedback = create_feedback(author_id=self.user.id, status="pending")
        invalid_transition = FeedbackModerationSerializer(
            feedback,
            data={"status": "hidden"},
            partial=True,
            context={"request": self.request},
        )
        rejected_without_reason = FeedbackModerationSerializer(
            feedback,
            data={"status": "rejected"},
            partial=True,
            context={"request": self.request},
        )
        approved = FeedbackModerationSerializer(
            feedback,
            data={"status": "approved"},
            partial=True,
            context={"request": self.request},
        )

        self.assertFalse(invalid_transition.is_valid())
        self.assertIn("status", invalid_transition.errors)
        self.assertFalse(rejected_without_reason.is_valid())
        self.assertIn("moderation_reason", rejected_without_reason.errors)
        self.assertTrue(approved.is_valid(), approved.errors)


class FeedbackPermissionTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.permission = IsOwnerOrAdmin()
        self.owner_id = uuid4()
        self.owner_user = build_user(user_id=self.owner_id, role="Civilian")
        self.other_user = build_user(role="Civilian")
        self.admin_user = build_user(role="ADMIN")
        self.feedback = create_feedback(author_id=self.owner_id, status="pending")
        self.comment = FeedbackComment.objects.create(
            feedback=self.feedback,
            author_id=self.owner_id,
            text="Owned comment",
        )
        self.attachment = create_attachment(feedback=self.feedback, uploader_id=self.owner_id)

    def _request_for(self, user):
        request = self.factory.patch("/api/feedback/resource/")
        request.user = user
        return request

    def test_owner_permission_matches_feedback_comment_attachment_and_like_owners(self):
        like = FeedbackLike.objects.create(feedback=self.feedback, user_id=self.owner_id)
        request = self._request_for(self.owner_user)

        for obj in (self.feedback, self.comment, self.attachment, like):
            with self.subTest(model=obj.__class__.__name__):
                self.assertTrue(self.permission.has_object_permission(request, SimpleNamespace(), obj))

    def test_non_owner_is_denied_and_admin_alias_is_allowed(self):
        self.assertFalse(
            self.permission.has_object_permission(
                self._request_for(self.other_user),
                SimpleNamespace(),
                self.attachment,
            )
        )
        self.assertTrue(
            self.permission.has_object_permission(
                self._request_for(self.admin_user),
                SimpleNamespace(),
                self.attachment,
            )
        )


class FeedbackVisibilityAndCrudTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner_id = uuid4()
        self.owner_user = build_user(user_id=self.owner_id, role="Citizen", first_name="Owner", last_name="User")
        self.other_user = build_user(role="Civilian", first_name="Other", last_name="User")
        self.admin_user = build_user(role="admin")
        self.approved_feedback = create_feedback(
            author_id=self.owner_id,
            status="approved",
            subject_type="hazard",
            text="Approved report",
        )
        self.pending_feedback = create_feedback(
            author_id=self.owner_id,
            status="pending",
            subject_type="system",
            text="Pending report",
        )
        self.hidden_feedback = create_feedback(
            author_id=self.owner_id,
            status="hidden",
            subject_type="forecast",
            text="Hidden report",
        )
        self.deleted_feedback = create_feedback(
            author_id=self.owner_id,
            status="approved",
            subject_type="hazard",
            text="Deleted report",
            is_deleted=True,
            deleted_at=timezone.now(),
            deleted_by_id=self.owner_id,
        )
        self.audit_patcher = patch("api.audit.publish_audit_log_event", return_value=True)
        self.audit_patcher.start()
        self.addCleanup(self.audit_patcher.stop)
        self.presigned_patcher = patch("api.utils.get_s3_client")
        self.mock_get_s3_client = self.presigned_patcher.start()
        self.addCleanup(self.presigned_patcher.stop)
        self.mock_get_s3_client.return_value.generate_presigned_url.return_value = PRESIGNED_URL

    def _list_feedback_ids(self, user=None):
        if user is not None:
            self.client.force_authenticate(user=user)
        else:
            self.client.force_authenticate(user=None)
        response = cast(Response, self.client.get(reverse("feedback-list-create")))
        self.assertEqual(response.status_code, 200)
        return {item["id"] for item in response.data["results"]}

    def test_public_list_shows_only_approved_non_deleted_feedback(self):
        ids = self._list_feedback_ids()

        self.assertIn(str(self.approved_feedback.id), ids)
        self.assertNotIn(str(self.pending_feedback.id), ids)
        self.assertNotIn(str(self.hidden_feedback.id), ids)
        self.assertNotIn(str(self.deleted_feedback.id), ids)

    def test_owner_list_includes_own_non_deleted_feedback_including_hidden_items(self):
        ids = self._list_feedback_ids(self.owner_user)

        self.assertIn(str(self.approved_feedback.id), ids)
        self.assertIn(str(self.pending_feedback.id), ids)
        self.assertIn(str(self.hidden_feedback.id), ids)
        self.assertNotIn(str(self.deleted_feedback.id), ids)

    def test_detail_visibility_matches_public_owner_admin_rules(self):
        anonymous_pending = self.client.get(reverse("feedback-detail", kwargs={"id": self.pending_feedback.id}))
        self.client.force_authenticate(user=self.owner_user)
        owner_pending = self.client.get(reverse("feedback-detail", kwargs={"id": self.pending_feedback.id}))
        self.client.force_authenticate(user=self.admin_user)
        admin_hidden = self.client.get(reverse("feedback-detail", kwargs={"id": self.hidden_feedback.id}))
        admin_deleted = self.client.get(reverse("feedback-detail", kwargs={"id": self.deleted_feedback.id}))

        self.assertEqual(anonymous_pending.status_code, 404)
        self.assertEqual(owner_pending.status_code, 200)
        self.assertEqual(admin_hidden.status_code, 200)
        self.assertEqual(admin_deleted.status_code, 200)

    def test_authenticated_user_can_create_feedback_without_real_jwt(self):
        self.client.force_authenticate(user=self.owner_user)
        response = cast(
            Response,
            self.client.post(
                reverse("feedback-list-create"),
                {"subject_type": "hazard", "location_code": 42, "text": "  deterministic report  "},
            ),
        )

        self.assertEqual(response.status_code, 201)
        feedback = Feedback.objects.get(id=response.data["id"])
        self.assertEqual(feedback.author_id, self.owner_id)
        self.assertEqual(feedback.author_role, "civilian")
        self.assertEqual(feedback.text, "deterministic report")
        self.assertTrue(AuditLog.objects.filter(action_code="feedback.create", target_id=str(feedback.id)).exists())

    def test_owner_can_edit_pending_feedback_but_not_approved_feedback(self):
        self.client.force_authenticate(user=self.owner_user)
        pending_response = self.client.patch(
            reverse("feedback-detail", kwargs={"id": self.pending_feedback.id}),
            {"text": "Updated pending"},
        )
        approved_response = self.client.patch(
            reverse("feedback-detail", kwargs={"id": self.approved_feedback.id}),
            {"text": "Updated approved"},
        )

        self.assertEqual(pending_response.status_code, 200)
        self.pending_feedback.refresh_from_db()
        self.assertEqual(self.pending_feedback.text, "Updated pending")
        self.assertEqual(approved_response.status_code, 403)

    def test_feedback_delete_is_soft_delete_for_owner(self):
        self.client.force_authenticate(user=self.owner_user)
        response = self.client.delete(reverse("feedback-detail", kwargs={"id": self.pending_feedback.id}))

        self.assertEqual(response.status_code, 204)
        self.pending_feedback.refresh_from_db()
        self.assertTrue(self.pending_feedback.is_deleted)
        self.assertEqual(self.pending_feedback.deleted_by_id, self.owner_id)
        self.assertTrue(Feedback.objects.filter(id=self.pending_feedback.id).exists())

    def test_admin_detail_update_cannot_bypass_moderation_fields(self):
        self.client.force_authenticate(user=self.admin_user)
        response = cast(
            Response,
            self.client.patch(
                reverse("feedback-detail", kwargs={"id": self.pending_feedback.id}),
                {"status": "approved"},
            ),
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("fields", response.data)
        self.pending_feedback.refresh_from_db()
        self.assertEqual(self.pending_feedback.status, "pending")


class FeedbackModerationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner_id = uuid4()
        self.owner_user = build_user(user_id=self.owner_id, role="Civilian")
        self.admin_user = build_user(role="admin")
        self.pending_feedback = create_feedback(author_id=self.owner_id, status="pending", subject_type="hazard")
        self.approved_feedback = create_feedback(author_id=self.owner_id, status="approved", subject_type="system")
        self.audit_patcher = patch("api.audit.publish_audit_log_event", return_value=True)
        self.audit_patcher.start()
        self.addCleanup(self.audit_patcher.stop)

    def test_non_admin_cannot_access_moderation_list_or_update(self):
        self.client.force_authenticate(user=self.owner_user)

        list_response = self.client.get(reverse("moderation-list"))
        update_response = self.client.patch(
            reverse("moderation-update", kwargs={"id": self.pending_feedback.id}),
            {"status": "approved"},
        )

        self.assertEqual(list_response.status_code, 403)
        self.assertEqual(update_response.status_code, 403)

    def test_admin_can_approve_pending_feedback_and_audit_transition(self):
        self.client.force_authenticate(user=self.admin_user)
        response = cast(
            Response,
            self.client.patch(
                reverse("moderation-update", kwargs={"id": self.pending_feedback.id}),
                {"status": "approved"},
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.pending_feedback.refresh_from_db()
        self.assertEqual(self.pending_feedback.status, "approved")
        self.assertEqual(self.pending_feedback.moderation_by, self.admin_user.id)
        self.assertIsNotNone(self.pending_feedback.moderated_at)
        self.assertTrue(AuditLog.objects.filter(action_code="feedback.moderate", target_id=str(self.pending_feedback.id)).exists())

    def test_reject_and_hide_require_reason(self):
        self.client.force_authenticate(user=self.admin_user)

        reject_response = self.client.patch(
            reverse("moderation-update", kwargs={"id": self.pending_feedback.id}),
            {"status": "rejected"},
        )
        hide_response = self.client.patch(
            reverse("moderation-update", kwargs={"id": self.approved_feedback.id}),
            {"status": "hidden"},
        )
        hide_with_reason = self.client.patch(
            reverse("moderation-update", kwargs={"id": self.approved_feedback.id}),
            {"status": "hidden", "moderation_reason": "contains private details"},
        )

        self.assertEqual(reject_response.status_code, 400)
        self.assertEqual(hide_response.status_code, 400)
        self.assertEqual(hide_with_reason.status_code, 200)
        self.approved_feedback.refresh_from_db()
        self.assertEqual(self.approved_feedback.status, "hidden")
        self.assertEqual(self.approved_feedback.moderation_reason, "contains private details")

    def test_admin_soft_delete_persists_reason_and_hides_from_public_list(self):
        self.client.force_authenticate(user=self.admin_user)
        response = cast(
            Response,
            self.client.post(
                reverse("moderation-soft-delete", kwargs={"id": self.pending_feedback.id}),
                {"deletion_reason": "policy violation"},
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.pending_feedback.refresh_from_db()
        self.assertTrue(self.pending_feedback.is_deleted)
        self.assertEqual(self.pending_feedback.deleted_by_id, self.admin_user.id)
        self.assertEqual(self.pending_feedback.deletion_reason, "policy violation")

        self.client.force_authenticate(user=None)
        list_response = self.client.get(reverse("feedback-list-create"))
        returned_ids = {item["id"] for item in list_response.data["results"]}
        self.assertNotIn(str(self.pending_feedback.id), returned_ids)

    def test_moderation_list_filters_status_and_soft_delete_state(self):
        self.pending_feedback.soft_delete(self.admin_user.id, deletion_reason="duplicate")
        self.client.force_authenticate(user=self.admin_user)

        deleted_response = cast(Response, self.client.get(reverse("moderation-list"), {"is_deleted": "true"}))
        approved_response = cast(Response, self.client.get(reverse("moderation-list"), {"status": "approved"}))

        self.assertEqual(deleted_response.status_code, 200)
        self.assertEqual({item["id"] for item in deleted_response.data["results"]}, {str(self.pending_feedback.id)})
        self.assertEqual(approved_response.status_code, 200)
        self.assertEqual({item["id"] for item in approved_response.data["results"]}, {str(self.approved_feedback.id)})


class FeedbackCommentAndLikeTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner_id = uuid4()
        self.owner_user = build_user(user_id=self.owner_id, role="Civilian")
        self.other_user = build_user(role="Civilian")
        self.admin_user = build_user(role="admin")
        self.approved_feedback = create_feedback(author_id=self.owner_id, status="approved")
        self.pending_feedback = create_feedback(author_id=self.owner_id, status="pending")
        self.owner_comment = FeedbackComment.objects.create(
            feedback=self.approved_feedback,
            author_id=self.owner_id,
            text="Original comment",
        )
        self.audit_patcher = patch("api.audit.publish_audit_log_event", return_value=True)
        self.audit_patcher.start()
        self.addCleanup(self.audit_patcher.stop)

    def test_comments_are_visible_only_for_readable_feedback(self):
        approved_response = self.client.get(
            reverse("comment-list-create", kwargs={"feedback_id": self.approved_feedback.id})
        )
        pending_response = self.client.get(
            reverse("comment-list-create", kwargs={"feedback_id": self.pending_feedback.id})
        )
        self.client.force_authenticate(user=self.owner_user)
        owner_pending_response = self.client.get(
            reverse("comment-list-create", kwargs={"feedback_id": self.pending_feedback.id})
        )

        self.assertEqual(approved_response.status_code, 200)
        self.assertEqual(approved_response.data["count"], 1)
        self.assertEqual(pending_response.status_code, 404)
        self.assertEqual(owner_pending_response.status_code, 200)

    def test_comment_write_allowed_only_on_approved_feedback(self):
        self.client.force_authenticate(user=self.other_user)
        pending_response = self.client.post(
            reverse("comment-list-create", kwargs={"feedback_id": self.pending_feedback.id}),
            {"text": "Blocked comment"},
        )
        approved_response = cast(
            Response,
            self.client.post(
                reverse("comment-list-create", kwargs={"feedback_id": self.approved_feedback.id}),
                {"text": "  Safe comment  "},
            ),
        )

        self.assertEqual(pending_response.status_code, 403)
        self.assertEqual(approved_response.status_code, 201)
        created_comment = FeedbackComment.objects.get(id=approved_response.data["id"])
        self.assertEqual(created_comment.text, "Safe comment")
        self.assertEqual(created_comment.author_id, self.other_user.id)

    def test_comment_delete_is_soft_delete_and_hidden_from_lists(self):
        self.client.force_authenticate(user=self.owner_user)
        delete_response = self.client.delete(reverse("comment-detail", kwargs={"id": self.owner_comment.id}))
        list_response = self.client.get(
            reverse("comment-list-create", kwargs={"feedback_id": self.approved_feedback.id})
        )

        self.assertEqual(delete_response.status_code, 204)
        self.owner_comment.refresh_from_db()
        self.assertTrue(self.owner_comment.is_deleted)
        self.assertEqual(self.owner_comment.deleted_by_id, self.owner_id)
        self.assertEqual(list_response.status_code, 200)
        self.assertNotIn(str(self.owner_comment.id), {item["id"] for item in list_response.data["results"]})

    def test_like_toggle_soft_deletes_and_allows_relike_without_exposing_liker_ids(self):
        self.client.force_authenticate(user=self.other_user)
        first_response = self.client.post(reverse("feedback-like-toggle", kwargs={"feedback_id": self.approved_feedback.id}))
        remove_response = self.client.post(reverse("feedback-like-toggle", kwargs={"feedback_id": self.approved_feedback.id}))
        second_response = self.client.post(reverse("feedback-like-toggle", kwargs={"feedback_id": self.approved_feedback.id}))
        list_response = cast(Response, self.client.get(reverse("feedback-like-list", kwargs={"feedback_id": self.approved_feedback.id})))

        self.assertEqual(first_response.status_code, 201)
        self.assertEqual(remove_response.status_code, 200)
        self.assertEqual(second_response.status_code, 201)
        self.assertEqual(FeedbackLike.objects.filter(feedback=self.approved_feedback, is_deleted=False).count(), 1)
        self.assertEqual(FeedbackLike.objects.filter(feedback=self.approved_feedback, is_deleted=True).count(), 1)
        self.assertEqual(list_response.data["likes_count"], 1)
        self.assertTrue(list_response.data["liked_by_current_user"])
        self.assertNotIn("results", list_response.data)
        self.assertNotIn(str(self.other_user.id), str(list_response.data))

    def test_like_write_denied_for_pending_feedback(self):
        self.client.force_authenticate(user=self.other_user)
        response = self.client.post(reverse("feedback-like-toggle", kwargs={"feedback_id": self.pending_feedback.id}))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(FeedbackLike.objects.count(), 0)


class FeedbackAttachmentEndpointTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner_id = uuid4()
        self.owner_user = build_user(user_id=self.owner_id, role="Citizen", first_name="Owner", last_name="User")
        self.other_user = build_user(role="Civilian", first_name="Other", last_name="User")
        self.admin_user = build_user(role="admin", first_name="Admin", last_name="User")
        self.approved_feedback = create_feedback(author_id=self.owner_id, status="approved")
        self.pending_feedback = create_feedback(author_id=self.owner_id, status="pending")
        self.attachment = create_attachment(feedback=self.approved_feedback, uploader_id=self.owner_id)
        create_attachment(
            feedback=self.approved_feedback,
            uploader_id=self.owner_id,
            file_name="deleted.jpg",
            is_deleted=True,
        )
        self.audit_patcher = patch("api.audit.publish_audit_log_event", return_value=True)
        self.audit_patcher.start()
        self.addCleanup(self.audit_patcher.stop)
        self.s3_patcher = patch("api.utils.get_s3_client")
        self.mock_get_s3_client = self.s3_patcher.start()
        self.addCleanup(self.s3_patcher.stop)
        self.mock_get_s3_client.return_value.generate_presigned_url.return_value = PUBLIC_PRESIGNED_URL

    def test_attachment_list_returns_public_metadata_without_internal_keys(self):
        response = cast(
            Response,
            self.client.get(reverse("attachment-upload", kwargs={"feedback_id": self.approved_feedback.id})),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        attachment_data = response.data["results"][0]
        self.assertEqual(attachment_data["id"], str(self.attachment.id))
        self.assertEqual(attachment_data["owner_type"], "feedback")
        self.assertEqual(attachment_data["owner_id"], str(self.approved_feedback.id))
        self.assertEqual(attachment_data["uploaded_by"], str(self.owner_id))
        self.assertEqual(attachment_data["file"], PUBLIC_PRESIGNED_URL)
        self.assertEqual(attachment_data["file_url"], PUBLIC_PRESIGNED_URL)
        self.assertIn("localhost:9000", attachment_data["file_url"])
        self.assertNotIn("minio:9000", attachment_data["file_url"])
        self.mock_get_s3_client.assert_called_with(endpoint_url="http://localhost:9000")
        self.assertNotIn("file_key", attachment_data)
        self.assertNotIn("file_hash", attachment_data)

    def test_non_owner_cannot_list_pending_feedback_attachments_but_owner_can(self):
        create_attachment(feedback=self.pending_feedback, uploader_id=self.owner_id, file_name="pending.jpg")
        self.client.force_authenticate(user=self.other_user)
        other_response = self.client.get(reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id}))
        self.client.force_authenticate(user=self.owner_user)
        owner_response = self.client.get(reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id}))

        self.assertEqual(other_response.status_code, 403)
        self.assertEqual(owner_response.status_code, 200)
        self.assertEqual(owner_response.data["count"], 1)

    @override_settings(
        FEEDBACK_ATTACHMENT_ALLOWED_EXTENSIONS=[".jpg"],
        FEEDBACK_ATTACHMENT_ALLOWED_MIME_TYPES=["image/jpeg"],
        FEEDBACK_ATTACHMENT_MAX_UPLOAD_SIZE_BYTES=1024,
    )
    @patch("api.views.upload_file_to_s3")
    def test_owner_can_upload_attachment_to_approved_feedback_with_mocked_s3(self, mock_upload_file_to_s3):
        self.client.force_authenticate(user=self.owner_user)
        upload = SimpleUploadedFile("safe.jpg", b"\xff\xd8\xffabc", content_type="image/jpeg")

        response = cast(
            Response,
            self.client.post(
                reverse("attachment-upload", kwargs={"feedback_id": self.approved_feedback.id}),
                {"file": upload},
            ),
        )

        self.assertEqual(response.status_code, 201)
        attachment = Attachment.objects.get(id=response.data["id"])
        self.assertEqual(attachment.feedback_id, self.approved_feedback.id)
        self.assertEqual(attachment.uploader_id, self.owner_id)
        self.assertEqual(attachment.uploader_name_snapshot, "Owner User")
        self.assertTrue(attachment.file_key.startswith(f"{self.approved_feedback.id}/"))
        mock_upload_file_to_s3.assert_called_once()

    @override_settings(
        FEEDBACK_ATTACHMENT_ALLOWED_EXTENSIONS=[".jpg"],
        FEEDBACK_ATTACHMENT_ALLOWED_MIME_TYPES=["image/jpeg"],
        FEEDBACK_ATTACHMENT_MAX_UPLOAD_SIZE_BYTES=1024,
    )
    @patch("api.views.upload_file_to_s3")
    def test_owner_can_upload_attachment_to_pending_feedback_with_mocked_s3(self, mock_upload_file_to_s3):
        self.client.force_authenticate(user=self.owner_user)
        upload = SimpleUploadedFile("safe.jpg", b"\xff\xd8\xffabc", content_type="image/jpeg")

        response = cast(
            Response,
            self.client.post(
                reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id}),
                {"file": upload},
            ),
        )

        self.assertEqual(response.status_code, 201)
        attachment = Attachment.objects.get(id=response.data["id"])
        self.assertEqual(attachment.feedback_id, self.pending_feedback.id)
        self.assertEqual(attachment.uploader_id, self.owner_id)
        self.assertEqual(attachment.uploader_name_snapshot, "Owner User")
        self.assertTrue(attachment.file_key.startswith(f"{self.pending_feedback.id}/"))
        mock_upload_file_to_s3.assert_called_once()

    @override_settings(
        FEEDBACK_ATTACHMENT_ALLOWED_EXTENSIONS=[".jpg"],
        FEEDBACK_ATTACHMENT_ALLOWED_MIME_TYPES=["image/jpeg"],
        FEEDBACK_ATTACHMENT_MAX_UPLOAD_SIZE_BYTES=1024,
    )
    @patch("api.views.upload_file_to_s3")
    def test_admin_can_upload_attachment_to_pending_feedback_with_mocked_s3(self, mock_upload_file_to_s3):
        self.client.force_authenticate(user=self.admin_user)
        upload = SimpleUploadedFile("safe.jpg", b"\xff\xd8\xffabc", content_type="image/jpeg")

        response = cast(
            Response,
            self.client.post(
                reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id}),
                {"file": upload},
            ),
        )

        self.assertEqual(response.status_code, 201)
        attachment = Attachment.objects.get(id=response.data["id"])
        self.assertEqual(attachment.feedback_id, self.pending_feedback.id)
        self.assertEqual(attachment.uploader_id, self.admin_user.id)
        self.assertEqual(attachment.uploader_name_snapshot, "Admin User")
        self.assertTrue(attachment.file_key.startswith(f"{self.pending_feedback.id}/"))
        mock_upload_file_to_s3.assert_called_once()

    def test_non_owner_cannot_upload_attachment_to_pending_feedback_before_storage_call(self):
        self.client.force_authenticate(user=self.other_user)
        upload = SimpleUploadedFile("safe.jpg", b"\xff\xd8\xffabc", content_type="image/jpeg")
        with patch("api.views.upload_file_to_s3") as mock_upload_file_to_s3:
            response = self.client.post(
                reverse("attachment-upload", kwargs={"feedback_id": self.pending_feedback.id}),
                {"file": upload},
            )

        self.assertEqual(response.status_code, 403)
        mock_upload_file_to_s3.assert_not_called()

    def test_owner_cannot_upload_attachment_to_deleted_feedback_before_storage_call(self):
        deleted_feedback = create_feedback(author_id=self.owner_id, status="pending")
        deleted_feedback.soft_delete(self.owner_id)
        self.client.force_authenticate(user=self.owner_user)
        upload = SimpleUploadedFile("safe.jpg", b"\xff\xd8\xffabc", content_type="image/jpeg")
        with patch("api.views.upload_file_to_s3") as mock_upload_file_to_s3:
            response = self.client.post(
                reverse("attachment-upload", kwargs={"feedback_id": deleted_feedback.id}),
                {"file": upload},
            )

        self.assertEqual(response.status_code, 403)
        mock_upload_file_to_s3.assert_not_called()

    def test_owner_can_retrieve_and_soft_delete_attachment(self):
        self.client.force_authenticate(user=self.owner_user)
        get_response = cast(Response, self.client.get(reverse("attachment-delete", kwargs={"id": self.attachment.id})))
        delete_response = self.client.delete(reverse("attachment-delete", kwargs={"id": self.attachment.id}))

        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(get_response.data["file_url"], PUBLIC_PRESIGNED_URL)
        self.assertEqual(delete_response.status_code, 204)
        self.attachment.refresh_from_db()
        self.assertTrue(self.attachment.is_deleted)
        self.assertEqual(self.attachment.deleted_by_id, self.owner_id)

    @override_settings(
        FEEDBACK_ATTACHMENT_MAX_UPLOAD_SIZE_BYTES=8,
        FEEDBACK_ATTACHMENT_ALLOWED_EXTENSIONS=[".jpg", ".pdf"],
        FEEDBACK_ATTACHMENT_ALLOWED_MIME_TYPES=["image/jpeg", "application/pdf"],
    )
    def test_upload_validation_hash_and_key_are_safe(self):
        oversized = SimpleUploadedFile("large.jpg", b"\xff\xd8\xff" + b"a" * 20, content_type="image/jpeg")
        with self.assertRaisesMessage(Exception, "File size exceeds"):
            validate_attachment_file(oversized)

        spoofed = SimpleUploadedFile("fake.jpg", b"bad", content_type="image/jpeg")
        with self.assertRaisesMessage(Exception, "File content does not match"):
            validate_attachment_file(spoofed)

        valid = SimpleUploadedFile("../unsafe.jpg", b"\xff\xd8\xffabc", content_type="image/jpeg")
        self.assertEqual(calculate_file_hash(valid), "bb50305eeb037e9f042bb96a4b894d570a7cdb7735d1599c80bc470943138a08")
        key = generate_file_key("feedback", self.approved_feedback.id, "../unsafe.jpg")
        self.assertTrue(key.startswith(f"{self.approved_feedback.id}/"))
        self.assertNotIn("..", key)
        self.assertRegex(key, r"/[a-f0-9]{32}-unsafe\.jpg$")


@override_settings(
    MINIO_BUCKET_FEEDBACK="feedback-tests",
    MINIO_ENDPOINT_INTERNAL="http://minio:9000",
)
class FeedbackMonitoringTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = MonitoringSummaryView.as_view()
        self.url = reverse("admin-monitoring-summary")
        self.admin_user = build_user(role="admin")
        self.s3_patcher = patch("api.utils.get_s3_client")
        self.mock_get_s3_client = self.s3_patcher.start()
        self.addCleanup(self.s3_patcher.stop)
        self.mock_get_s3_client.return_value.head_bucket.return_value = None

    def _get_response_data(self) -> tuple[int, dict[str, Any]]:
        request = self.factory.get(self.url)
        force_authenticate(request, user=self.admin_user)
        response = cast(Response, self.view(request))
        self.assertIsInstance(response, Response)
        response.render()
        return response.status_code, cast(dict[str, Any], response.data)

    def test_monitoring_summary_returns_feedback_contract_with_mocked_storage(self):
        now = timezone.now()
        approved = create_feedback(
            author_id=uuid4(),
            author_role="admin",
            subject_type="system",
            status="approved",
            created_at=now - timedelta(hours=6),
            moderated_at=now - timedelta(hours=2),
            moderation_by=uuid4(),
        )
        pending = create_feedback(
            author_id=uuid4(),
            author_role="civilian",
            subject_type="hazard",
            status="pending",
            created_at=now - timedelta(hours=3),
        )
        rejected = create_feedback(
            author_id=uuid4(),
            author_role="local_government",
            subject_type="forecast",
            status="rejected",
            created_at=now - timedelta(days=2),
            moderated_at=now - timedelta(days=1),
            moderation_by=uuid4(),
            moderation_reason="Insufficient detail",
        )
        FeedbackComment.objects.create(feedback=approved, author_id=uuid4(), text="Approved comment")
        FeedbackLike.objects.create(feedback=approved, user_id=uuid4())
        create_attachment(feedback=pending, uploader_id=pending.author_id, file_name="photo.jpg")
        create_attachment(feedback=approved, uploader_id=approved.author_id, file_name="deleted.jpg", is_deleted=True)
        AuditLog.objects.create(
            actor_id=uuid4(),
            action_code="feedback.moderated",
            target_entity="feedback",
            target_id=str(rejected.id),
            changes_json={"status": "rejected"},
            ip_address="127.0.0.1",
        )

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["contract_version"], "feedback-admin-monitoring.v1")
        self.assertEqual(data["service_name"], "feedback-service")
        self.assertEqual(data["service_identity"]["service_domain"], "feedback")
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["database"]["status"], "healthy")
        self.assertEqual(data["health"]["dependencies"]["object_storage"]["status"], "healthy")
        self.assertTrue(data["health"]["dependencies"]["object_storage"]["configured"])
        self.assertNotIn("bucket_name", data["health"]["dependencies"]["object_storage"])
        self.assertEqual(data["usage_counters"]["feedback_items"], 3)
        self.assertEqual(data["usage_counters"]["comments"], 1)
        self.assertEqual(data["usage_counters"]["likes"], 1)
        self.assertEqual(data["usage_counters"]["attachments"], 2)
        self.assertEqual(data["usage_counters"]["active_attachments"], 1)
        self.assertEqual(data["usage_counters"]["soft_deleted_attachments"], 1)
        self.assertEqual(data["domain_counts"]["feedback_by_status"], {"approved": 1, "pending": 1, "rejected": 1})
        self.assertEqual(data["moderation"]["backlog"]["pending_feedback"], 1)
        self.assertEqual(data["moderation"]["sla"]["indicators"]["resolved_feedback"], 2)
        self.assertEqual(data["data_quality"]["status"], "healthy")
        self.assertEqual(data["issues"]["errors"], [])
        self.assertTrue(data["generated_at"].endswith("Z"))

    def test_monitoring_summary_degrades_for_closed_feedback_without_moderated_at(self):
        create_feedback(status="approved", moderation_by=uuid4(), moderated_at=None)

        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["data_quality"]["status"], "degraded")
        self.assertEqual(data["data_quality"]["indicators"]["closed_without_moderated_at"], 1)
        self.assertEqual(data["quality_summary"]["flagged_count"], 1)

    @override_settings(MONITORING_SERVICE_TOKEN="service-token")
    def test_monitoring_summary_accepts_service_token(self):
        client = APIClient()

        response = cast(
            Response,
            client.get(
                self.url,
                HTTP_AUTHORIZATION="Bearer service-token",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["service_name"], "feedback-service")

    @patch(
        "api.monitoring._get_database_dependency",
        return_value={"status": "unhealthy", "latency_ms": None, "error": "database_health_check_failed"},
    )
    def test_monitoring_summary_returns_placeholders_when_database_check_fails(self, _mock_database_dependency):
        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "unhealthy")
        self.assertEqual(data["usage_counters"]["feedback_items"], None)
        self.assertEqual(data["domain_counts"]["feedback_by_status"], {})
        self.assertEqual(data["data_freshness"]["status"], "unknown")
        self.assertEqual(data["issues"]["errors"][0]["code"], "database_unavailable")

    @patch("api.monitoring._build_monitoring_sections", side_effect=RuntimeError("boom"))
    def test_monitoring_summary_returns_degraded_placeholders_when_aggregation_fails(self, _mock_build_sections):
        status_code, data = self._get_response_data()

        self.assertEqual(status_code, 200)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["moderation"]["status"], "unknown")
        self.assertEqual(data["quality_summary"]["status"], "unknown")
        self.assertEqual(data["issues"]["errors"][0]["code"], "summary_aggregation_failed")

    @patch("api.monitoring.connection.cursor", side_effect=RuntimeError("raw database secret"))
    def test_database_dependency_sanitizes_exception_details(self, _mock_cursor):
        dependency = _get_database_dependency()

        self.assertEqual(dependency["status"], "unhealthy")
        self.assertEqual(dependency["error"], "database_health_check_failed")
        self.assertNotIn("raw database secret", str(dependency))

    def test_object_storage_dependency_sanitizes_exception_details(self):
        self.mock_get_s3_client.return_value.head_bucket.side_effect = RuntimeError("raw minio secret")

        dependency = _get_object_storage_dependency()

        self.assertEqual(dependency["status"], "unhealthy")
        self.assertEqual(dependency["error"], "object_storage_health_check_failed")
        self.assertNotIn("raw minio secret", str(dependency))


class FeedbackAuditAndSecurityTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory(enforce_csrf_checks=True)
        self.owner_id = uuid4()
        self.owner_user = build_user(user_id=self.owner_id, role="Civilian")
        self.feedback = create_feedback(author_id=self.owner_id, status="approved", text="Private feedback text")

    def test_audit_snapshot_redacts_content_and_file_metadata(self):
        attachment = create_attachment(
            feedback=self.feedback,
            uploader_id=self.owner_id,
            file_key="secret/key.jpg",
            file_name="secret.jpg",
            file_hash="secret-hash",
        )

        feedback_snapshot = build_instance_snapshot(self.feedback)
        attachment_snapshot = build_instance_snapshot(attachment)
        audit = log_audit_event(
            request=None,
            action_code="feedback.audit.test",
            target_entity="Feedback",
            target_id=self.feedback.id,
            changes_json={"text": "private", "after": attachment_snapshot},
            actor_id=self.owner_id,
        )

        self.assertNotIn("text", feedback_snapshot)
        self.assertNotIn("file_key", attachment_snapshot)
        self.assertNotIn("file_hash", attachment_snapshot)
        self.assertEqual(audit.changes_json["text"], "[REDACTED]")
        self.assertNotIn("secret/key.jpg", str(audit.changes_json))

    @patch("api.audit.publish_audit_log_event", return_value=False)
    def test_audit_outbox_is_created_without_network_publish_inside_test_transaction(self, mock_publish):
        audit = log_audit_event(
            request=None,
            action_code="feedback.outbox.test",
            target_entity="Feedback",
            target_id=self.feedback.id,
            changes_json={"status": "tested"},
            actor_id=self.owner_id,
        )

        mock_publish.assert_not_called()
        outbox = AuditEventOutbox.objects.get(audit_log=audit)
        self.assertEqual(outbox.status, AuditEventOutbox.STATUS_PENDING)
        self.assertEqual(outbox.attempts, 0)
        self.assertEqual(outbox.payload_json["id"], str(audit.id))

    def test_audit_publish_failure_keeps_pending_outbox_when_commit_callback_runs(self):
        with patch("api.audit.publish_audit_log_event", return_value=False):
            with execute_on_commit_callbacks():
                audit = log_audit_event(
                    request=None,
                    action_code="feedback.outbox.commit.test",
                    target_entity="Feedback",
                    target_id=self.feedback.id,
                    changes_json={"status": "tested"},
                    actor_id=self.owner_id,
                )

        outbox = AuditEventOutbox.objects.get(audit_log=audit)
        self.assertEqual(outbox.status, AuditEventOutbox.STATUS_PENDING)
        self.assertEqual(outbox.attempts, 1)
        self.assertIn("Kafka publish returned false", outbox.last_error)

    @override_settings(TRUSTED_PROXY_CIDRS=["10.0.0.0/8"])
    def test_client_ip_trusts_forwarded_header_only_from_trusted_proxy(self):
        trusted_request = self.factory.get("/", HTTP_X_FORWARDED_FOR="203.0.113.10", REMOTE_ADDR="10.1.1.1")
        untrusted_request = self.factory.get("/", HTTP_X_FORWARDED_FOR="203.0.113.10", REMOTE_ADDR="198.51.100.1")

        self.assertEqual(get_client_ip(trusted_request), "203.0.113.10")
        self.assertEqual(get_client_ip(untrusted_request), "198.51.100.1")

    def test_cookie_token_authenticates_user(self):
        request = self.factory.get("/", HTTP_COOKIE="access_token=abc")
        auth = MicroserviceJWTAuthentication()

        with patch.object(
            auth,
            "get_validated_token",
            return_value={"user_id": self.owner_id, "username": "owner", "role": "Civilian"},
        ):
            user, validated_token = auth.authenticate(request)

        self.assertEqual(user.id, self.owner_id)
        self.assertEqual(user.username, "owner")
        self.assertEqual(user.role, "Civilian")
        self.assertEqual(validated_token["user_id"], self.owner_id)

    def test_debug_settings_trust_local_frontend_for_cookie_csrf(self):
        self.assertIn("http://localhost:5173", feedback_settings.CORS_ALLOWED_ORIGINS)
        self.assertIn("http://localhost:5173", feedback_settings.CSRF_TRUSTED_ORIGINS)

    def test_cookie_post_accepts_matching_csrf_cookie_and_header_from_local_frontend(self):
        csrf_token = "a" * 32
        request = self.factory.post(
            "/",
            {"text": "test"},
            HTTP_COOKIE=f"access_token=abc; csrftoken={csrf_token}",
            HTTP_X_CSRFTOKEN=csrf_token,
            HTTP_ORIGIN="http://localhost:5173",
        )
        auth = MicroserviceJWTAuthentication()

        with patch.object(
            auth,
            "get_validated_token",
            return_value={"user_id": self.owner_id, "username": "owner", "role": "Civilian"},
        ) as mock_validate:
            user, validated_token = auth.authenticate(request)

        mock_validate.assert_called_once()
        self.assertEqual(user.id, self.owner_id)
        self.assertEqual(validated_token["user_id"], self.owner_id)

    def test_cookie_post_csrf_failure_preserves_permission_denied(self):
        auth = MicroserviceJWTAuthentication()
        cases = [
            (self.factory.post("/", {"text": "test"}, HTTP_COOKIE="access_token=abc"), "missing csrf"),
            (
                self.factory.post(
                    "/",
                    {"text": "test"},
                    HTTP_COOKIE="access_token=abc; csrftoken=expected-csrf-token",
                    HTTP_X_CSRFTOKEN="wrong-csrf-token",
                ),
                "invalid csrf",
            ),
        ]

        for request, label in cases:
            with self.subTest(label=label):
                with patch.object(auth, "get_validated_token") as mock_validate:
                    with self.assertRaises(PermissionDenied) as raised:
                        auth.authenticate(request)

                mock_validate.assert_not_called()
                self.assertIn("Request verification failed", str(raised.exception))
                self.assertNotIn("Token validation failed", str(raised.exception))

    def test_invalid_token_preserves_authentication_failed_status(self):
        request = self.factory.get("/", HTTP_COOKIE="access_token=invalid-token")
        auth = MicroserviceJWTAuthentication()

        with patch.object(auth, "get_validated_token", side_effect=AuthenticationFailed("Invalid token.")):
            with self.assertRaises(AuthenticationFailed) as raised:
                auth.authenticate(request)

        self.assertEqual(raised.exception.status_code, 401)
        self.assertIn("Invalid token", str(raised.exception))
        self.assertNotIn("Token validation failed", str(raised.exception))

    def test_jwt_config_uses_runtime_signing_key_setting(self):
        self.assertEqual(feedback_settings.SIMPLE_JWT["SIGNING_KEY"], feedback_settings.JWT_SIGNING_KEY)

    @patch("api.authentication.MicroserviceJWTAuthentication.get_header", side_effect=RuntimeError("raw jwt secret"))
    def test_jwt_authentication_returns_generic_unexpected_error(self, _mock_get_header):
        request = self.factory.get("/")
        auth = MicroserviceJWTAuthentication()

        with self.assertRaisesMessage(Exception, "Token validation failed.") as raised:
            auth.authenticate(request)

        self.assertNotIn("raw jwt secret", str(raised.exception))


class FeedbackSchemaDocsExposureTests(TestCase):
    def tearDown(self):
        import apps.urls as app_urls

        importlib.reload(app_urls)
        clear_url_caches()
        super().tearDown()

    def _reload_urlpatterns(self):
        import apps.urls as app_urls

        reloaded_urls = importlib.reload(app_urls)
        clear_url_caches()
        return reloaded_urls.urlpatterns

    @override_settings(EXPOSE_API_SCHEMA=False, EXPOSE_API_DOCS=False)
    def test_schema_docs_routes_are_not_registered_when_disabled(self):
        patterns = self._reload_urlpatterns()
        names = {getattr(pattern, "name", None) for pattern in patterns}

        self.assertNotIn("schema", names)
        self.assertNotIn("swagger-ui", names)
        self.assertNotIn("redoc", names)

    @override_settings(EXPOSE_API_SCHEMA=True, EXPOSE_API_DOCS=True)
    def test_schema_docs_routes_require_feedback_admin_when_enabled(self):
        patterns = {
            pattern.name: pattern
            for pattern in self._reload_urlpatterns()
            if getattr(pattern, "name", None)
        }

        for route_name in ("schema", "swagger-ui", "redoc"):
            with self.subTest(route_name=route_name):
                permission_classes = patterns[route_name].callback.view_initkwargs["permission_classes"]
                self.assertEqual(permission_classes, [IsAdmin])
