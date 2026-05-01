from __future__ import annotations

import importlib

from django.test import TestCase, override_settings
from django.urls import clear_url_caches

from api.permissions import IsAdmin


class CampaignSchemaDocsExposureTests(TestCase):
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
    def test_schema_docs_routes_require_campaign_admin_when_enabled(self):
        patterns = {
            pattern.name: pattern
            for pattern in self._reload_urlpatterns()
            if getattr(pattern, "name", None)
        }

        for route_name in ("schema", "swagger-ui", "redoc"):
            with self.subTest(route_name=route_name):
                permission_classes = patterns[route_name].callback.view_initkwargs["permission_classes"]
                self.assertEqual(permission_classes, [IsAdmin])
