"""Tests for what the action log keeps about the model licence policy."""

from frigate.config.config import FrigateConfig
from frigate.test.test_action_log_config import ConfigRouteTestCase


class TestModelPolicyEntries(ConfigRouteTestCase):
    def test_both_routes_record_the_flag(self) -> None:
        response = self.set(data={"allow_restricted_models": True})
        self.assertEqual(response.status_code, 200)
        text = self.read().replace(
            "allow_restricted_models: true", "allow_restricted_models: false"
        )
        self.assertEqual(self.save(text).status_code, 200)

        entry = ("config.change", "ok", None, ["allow_restricted_models"])
        self.assertEqual(self.changes(), [entry, entry])

    def test_a_refused_feature_is_recorded_as_an_error(self) -> None:
        response = self.set(data={"lpr": {"enabled": True}})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.changes(), [("config.change", "error", None, None)])

    def test_a_restored_copy_keeps_the_feature_off(self) -> None:
        good = self.read() + "lpr:\n  enabled: true\n"
        with open(f"{self.config_path}.last_good", "w") as copy:
            copy.write(good)
        self.write("cameras: [")

        response = self.client.post("/config/last_good/restore")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.read(), good)
        config = FrigateConfig.parse_yaml(good)
        self.assertFalse(config.lpr.enabled)
        self.assertEqual(config.restricted_models_disabled, ["lpr"])
