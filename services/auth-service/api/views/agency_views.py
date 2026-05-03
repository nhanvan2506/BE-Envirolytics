import logging

from django.http import FileResponse, Http404
from django.db.models import Q
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from ..audit import build_changes, build_instance_snapshot, log_audit_event
from ..models import Agency, User
from ..permissions import IsAdmin, normalize_role_name
from ..security import enforce_csrf, should_enforce_csrf
from ..serializers import (
    AgencyCreateSerializer,
    AgencyReadSerializer,
    AgencyUpdateLogoSerializer,
    AgencyUpdateSerializer,
)
from ..serializers.common_validators import (
    MINIO_ACCESS_KEY,
    MINIO_BUCKET_IAM,
    MINIO_ENDPOINT_INTERNAL,
    MINIO_SECRET_KEY,
    boto3,
)

logger = logging.getLogger(__name__)


def _can_manage_agencies(user: User) -> bool:
    role = normalize_role_name(getattr(user, "role", None))
    return role in {
        normalize_role_name(User.Role.ADMIN),
        normalize_role_name(User.Role.LOCAL_GOV),
    }




def _parse_boolean_query_param(value: str | None) -> bool | None:
    if value is None:
        return None

    normalized_value = value.strip().lower()
    if normalized_value in {"1", "true", "yes"}:
        return True
    if normalized_value in {"0", "false", "no"}:
        return False
    return None


@extend_schema_view(
    post=extend_schema(
        summary="Register a new agency contact",
        description="Create a new agency contact directory entry.",
        request=AgencyCreateSerializer,
        responses={201: AgencyReadSerializer},
    ),
    get=extend_schema(
        summary="List agency contacts",
        description="List agency contact directory entries for Admin and LocalGov users.",
        request=None,
        responses={200: AgencyReadSerializer(many=True)},
    ),
)
class AgencyListCreateView(generics.ListCreateAPIView):
    queryset = Agency.objects.all()
    lookup_field = "id"
    permission_classes = [IsAuthenticated]

    def _ensure_directory_permission(self):
        if not _can_manage_agencies(self.request.user):
            raise PermissionDenied("You do not have permission to access agencies.")

    def get_queryset(self):
        self._ensure_directory_permission()
        queryset = Agency.objects.all().order_by("name")
        query_params = self.request.query_params
        search = query_params.get("search", "").strip()
        verified_filter = _parse_boolean_query_param(query_params.get("verified"))
        status_filter = query_params.get("status", "").strip()
        is_admin_request = normalize_role_name(
            getattr(self.request.user, "role", None)
        ) == normalize_role_name(User.Role.ADMIN)

        if is_admin_request:
            logger.info(
                "Agency contact directory requested by admin user",
                extra={
                    "actor_id": str(getattr(self.request.user, "id", "")),
                    "verified_filter": verified_filter,
                    "search": search,
                },
            )
            if verified_filter is not None:
                queryset = queryset.filter(is_verified=verified_filter)
            if status_filter:
                queryset = queryset.filter(status=status_filter)

        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(email__icontains=search)
                | Q(location__icontains=search)
                | Q(contact_information__icontains=search)
            )

        return queryset

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AgencyCreateSerializer
        return AgencyReadSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        read_serializer = AgencyReadSerializer(
            serializer.instance,
            context=self.get_serializer_context(),
        )
        headers = self.get_success_headers(read_serializer.data)
        return Response(
            read_serializer.data,
            status=status.HTTP_201_CREATED,
            headers=headers,
        )

    def perform_create(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        self._ensure_directory_permission()

        created_agency = serializer.save()
        log_audit_event(
            request=self.request,
            action_code="auth.agency.create",
            target_entity="Agency",
            target_id=created_agency.id,
            changes_json={
                "after": build_instance_snapshot(created_agency),
            },
        )


@extend_schema(
    summary="Retrieve or update an agency contact",
    description="Retrieve or update a single agency contact directory entry for Admin and LocalGov users.",
    request=AgencyUpdateSerializer,
    responses={200: AgencyReadSerializer},
)
class AgencyRetrieveUpdateView(generics.RetrieveUpdateAPIView):
    queryset = Agency.objects.all()
    lookup_field = "id"
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if not _can_manage_agencies(self.request.user):
            raise PermissionDenied("You do not have permission to access agencies.")
        return Agency.objects.all()

    def get_serializer_class(self):
        if self.request.method in {"PUT", "PATCH"}:
            return AgencyUpdateSerializer
        return AgencyReadSerializer

    def put(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def patch(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        read_serializer = AgencyReadSerializer(
            serializer.instance,
            context=self.get_serializer_context(),
        )
        return Response(read_serializer.data, status=status.HTTP_200_OK)

    def perform_update(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)

        agency = self.get_object()
        before_snapshot = build_instance_snapshot(agency)
        updated_agency = serializer.save()
        after_snapshot = build_instance_snapshot(updated_agency)
        log_audit_event(
            request=self.request,
            action_code="auth.agency.update",
            target_entity="Agency",
            target_id=updated_agency.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )


AgencyRetrieveView = AgencyRetrieveUpdateView


@extend_schema(
    summary="Verify an agency contact",
    description="Verify an agency contact directory entry. Admin only.",
    request=None,
    responses={200: AgencyReadSerializer},
)
class AgencyVerifyView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request: Request, id) -> Response:
        if should_enforce_csrf(request):
            enforce_csrf(request)

        agency = generics.get_object_or_404(Agency, id=id)
        before_snapshot = build_instance_snapshot(
            agency,
            include_fields={"is_verified", "status"},
        )
        logger.info(
            "Agency contact verification requested",
            extra={
                "actor_id": str(getattr(request.user, "id", "")),
                "actor_role": getattr(request.user, "role", None),
                "agency_id": str(agency.id),
                "agency_is_verified": agency.is_verified,
                "agency_status": agency.status,
            },
        )

        updated_fields = []
        if not agency.is_verified:
            agency.is_verified = True
            updated_fields.append("is_verified")
        if agency.status != Agency.Status.ACTIVE:
            agency.status = Agency.Status.ACTIVE
            updated_fields.append("status")

        if updated_fields:
            agency.save(update_fields=[*updated_fields, "updated_at"])

        after_snapshot = build_instance_snapshot(
            agency,
            include_fields={"is_verified", "status"},
        )
        logger.info(
            "Agency contact verification completed",
            extra={
                "actor_id": str(getattr(request.user, "id", "")),
                "agency_id": str(agency.id),
                "updated_fields": updated_fields,
                "agency_is_verified": agency.is_verified,
                "agency_status": agency.status,
            },
        )
        log_audit_event(
            request=request,
            action_code="auth.agency.verify",
            target_entity="Agency",
            target_id=agency.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

        serializer = AgencyReadSerializer(
            agency,
            context={"request": request},
        )
        return Response(serializer.data, status=status.HTTP_200_OK)


@extend_schema(
    summary="Upload or replace agency logo",
    description="Upload or replace an agency contact logo using MinIO storage.",
    request=AgencyUpdateLogoSerializer,
    responses={200: AgencyReadSerializer},
)
class AgencyLogoUploadView(generics.UpdateAPIView):
    queryset = Agency.objects.all()
    serializer_class = AgencyUpdateLogoSerializer
    lookup_field = "id"
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get_object(self):
        agency = super().get_object()
        if not _can_manage_agencies(self.request.user):
            raise PermissionDenied("You do not have permission to update agency logos.")
        return agency

    def get(self, request, *args, **kwargs):
        agency = self.get_object()
        if not agency.logo_key:
            raise Http404("Agency logo not found.")

        s3_client = boto3.client(
            "s3",
            endpoint_url=MINIO_ENDPOINT_INTERNAL,
            aws_access_key_id=MINIO_ACCESS_KEY,
            aws_secret_access_key=MINIO_SECRET_KEY,
            region_name="us-east-1",
        )
        try:
            s3_response = s3_client.get_object(
                Bucket=MINIO_BUCKET_IAM,
                Key=agency.logo_key,
            )
        except Exception as exc:
            logger.warning(
                "Agency logo object could not be loaded. Agency ID: %s, Error type: %s",
                agency.id,
                type(exc).__name__,
            )
            raise Http404("Agency logo not found.") from exc

        content_type = s3_response.get("ContentType") or "image/jpeg"
        return FileResponse(s3_response["Body"], content_type=content_type)

    def post(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def put(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def patch(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        read_serializer = AgencyReadSerializer(
            instance,
            context=self.get_serializer_context(),
        )
        return Response(read_serializer.data, status=status.HTTP_200_OK)

    def perform_update(self, serializer):
        if should_enforce_csrf(self.request):
            enforce_csrf(self.request)
        agency = self.get_object()
        before_snapshot = build_instance_snapshot(agency, include_fields={"logo_key"})
        updated_agency = serializer.save()
        after_snapshot = build_instance_snapshot(updated_agency, include_fields={"logo_key"})
        log_audit_event(
            request=self.request,
            action_code="auth.agency.logo.update",
            target_entity="Agency",
            target_id=updated_agency.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )
