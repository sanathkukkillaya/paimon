import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.realm import (  # noqa: E402
    OFFICE,
    PERSONAL,
    RealmConfig,
    RealmValidationError,
    validate_realm_config,
    validate_realm_configs,
)


class RealmConfigTests(unittest.TestCase):
    def test_personal_default_is_local_only_safe(self):
        config = RealmConfig()

        self.assertIs(validate_realm_config(config), config)

    def test_office_rejects_unrestricted_app_launching(self):
        config = RealmConfig(
            name=OFFICE,
            env_file=".env.office",
            data_dir="data-office",
            skills_dir="skills-office",
            allowed_apps_unrestricted=True,
        )

        with self.assertRaises(RealmValidationError):
            validate_realm_config(config)

    def test_realm_set_requires_separate_env_data_and_skills(self):
        configs = [
            RealmConfig(name=PERSONAL, env_file=".env.personal", data_dir="data-personal", skills_dir="skills-personal"),
            RealmConfig(name=OFFICE, env_file=".env.office", data_dir="data-office", skills_dir="skills-office"),
        ]

        self.assertEqual(validate_realm_configs(configs), configs)

    def test_realm_set_rejects_shared_paths(self):
        configs = [
            RealmConfig(name=PERSONAL, env_file=".env.personal", data_dir="data", skills_dir="skills-personal"),
            RealmConfig(name=OFFICE, env_file=".env.office", data_dir="data", skills_dir="skills-office"),
        ]

        with self.assertRaises(RealmValidationError):
            validate_realm_configs(configs)

    def test_non_pwa_api_must_stay_loopback(self):
        config = RealmConfig(api_bind_host="0.0.0.0")

        with self.assertRaises(RealmValidationError):
            validate_realm_config(config)

    def test_pwa_requires_auth_and_non_loopback_requires_private_transport(self):
        missing_auth = RealmConfig(pwa_enabled=True, token_auth_enabled=False, private_transport_enabled=True)
        local_pwa = RealmConfig(pwa_enabled=True, token_auth_enabled=True, private_transport_enabled=False)
        remote_without_transport = RealmConfig(
            pwa_enabled=True, token_auth_enabled=True, private_transport_enabled=False, api_bind_host="0.0.0.0"
        )
        ready = RealmConfig(
            pwa_enabled=True, token_auth_enabled=True, private_transport_enabled=True, api_bind_host="0.0.0.0"
        )

        with self.assertRaises(RealmValidationError):
            validate_realm_config(missing_auth)
        with self.assertRaises(RealmValidationError):
            validate_realm_config(remote_without_transport)
        self.assertIs(validate_realm_config(local_pwa), local_pwa)
        self.assertIs(validate_realm_config(ready), ready)


if __name__ == "__main__":
    unittest.main()
