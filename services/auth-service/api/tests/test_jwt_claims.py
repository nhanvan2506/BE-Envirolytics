
from django.test import TestCase
from django.urls import reverse

from api.models import User, UserSession
from api.serializers import CustomTokenObtainPairSerializer

class JwtClaimReductionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="jwtuser",
            email="jwt@example.com",
            password="Strongpass123!",
            first_name="Jwt",
            last_name="User",
            phone="0123456781",
            region_id=1,
            role=User.Role.ADMIN,
            status=User.Status.ACTIVE,
        )

    def test_custom_token_does_not_include_pii_claims(self):
        refresh = CustomTokenObtainPairSerializer.get_token(self.user)
        access = refresh.access_token

        for token in (refresh, access):
            payload = token.payload
            self.assertEqual(str(payload["user_id"]), str(self.user.id))
            self.assertEqual(payload["role"], User.Role.ADMIN)
            self.assertNotIn("email", payload)
            self.assertNotIn("first_name", payload)
            self.assertNotIn("last_name", payload)
            self.assertNotIn("avatar_url", payload)
            self.assertNotIn("full_name", payload)

    def test_current_profile_endpoint_still_returns_pii(self):
        session = UserSession.objects.create(
            user=self.user,
            refresh_jti="profile-test-refresh-jti",
            user_agent="profile-test-agent",
            ip_address="127.0.0.1",
        )
        refresh = CustomTokenObtainPairSerializer.get_token(self.user)
        refresh["sid"] = str(session.session_key)
        access = refresh.access_token
        access["sid"] = str(session.session_key)
        self.client.cookies["access_token"] = str(access)

        response = self.client.get(
            reverse("user-profile-current"),
            HTTP_USER_AGENT="profile-test-agent",
            REMOTE_ADDR="127.0.0.1",
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["email"], self.user.email)
        self.assertEqual(payload["first_name"], self.user.first_name)
        self.assertEqual(payload["last_name"], self.user.last_name)
        self.assertEqual(payload["role"], self.user.role)
        self.assertIn("avatar_url", payload)

