from shared.email_sender import send_otp_email, send_password_reset_email

from ..security import create_user_session, revoke_prior_device_sessions, should_enforce_csrf
from .auth_views import (
    ActivationConfirmView,
    ActivationResendRateThrottle,
    ActivationResendView,
    CookieTokenRefreshView,
    CustomTokenObtainPairView,
    ForgotPasswordRateThrottle,
    ForgotPasswordView,
    LoginRateThrottle,
    OtpRateThrottle,
    ResetPasswordConfirmRateThrottle,
    ResetPasswordConfirmView,
    _build_frontend_origin,
    _build_password_reset_url,
    _normalize_origin,
    _record_failed_login,
    _reset_login_failures,
    _send_activation_otp,
    _send_password_reset_link,
    csrf,
    logout,
    set_auth_cookies,
)
from .user_views import (
    UserAvatarUploadView,
    UserListCreateView,
    UserProfileUpdateView,
    UserRetrieveUpdateDestroyView,
    _generate_avatar_url,
    _is_last_active_admin,
    _would_remove_active_admin,
    get_user_activity_summary,
    get_user_name,
    get_user_profile,
)
from .agency_views import (
    AgencyListCreateView,
    AgencyLogoUploadView,
    AgencyRetrieveView,
    AgencyVerifyView,
    _can_manage_agencies,
    _can_manage_agency,
    _parse_boolean_query_param,
)
from .report_views import (
    AgencyReportCreateSerializer,
    AgencyReportCreateView,
    AgencyReportPreviewView,
    ServiceUnavailable,
    _build_excel_report_preview,
    _build_pdf_report_preview,
    _build_report_preview_payload,
    _serialize_report_agency,
)
from .audit_views import AuditLogListView
