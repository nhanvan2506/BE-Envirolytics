import importlib

from django.test import SimpleTestCase


class MonitoringImportRegressionTests(SimpleTestCase):
    def test_monitoring_modules_import_without_circular_import_error(self):
        module_names = [
            "api.monitoring.analytics.auth_stats",
            "api.monitoring.logs_viewer",
            "api.monitoring.audit.viewer",
            "api.monitoring.services_control",
            "api.monitoring.system.control",
            "api.monitoring.pipelines",
            "api.monitoring.system.pipelines",
            "api.monitoring.dashboards",
            "api.monitoring",
        ]

        for module_name in module_names:
            with self.subTest(module_name=module_name):
                importlib.import_module(module_name)
