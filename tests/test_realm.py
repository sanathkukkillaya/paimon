import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.realm import (  # noqa: E402
    OFFICE,
    PERSONAL,
    RealmConfig,
    RealmLink,
    RealmValidationError,
    parse_realm_links,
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

    def test_realm_identity_links_and_notice_validate(self):
        config = RealmConfig(
            name="office", label="Office", color="#b3261e",
            links=(RealmLink("personal", "https://personal.example/"),),
            notice="Office infrastructure notice",
        )
        self.assertIs(validate_realm_config(config), config)
        self.assertEqual(parse_realm_links("office=https://office.example/; personal=http://localhost:8765/"), (
            RealmLink("office", "https://office.example/"),
            RealmLink("personal", "http://localhost:8765/"),
        ))

    def test_realm_link_parser_rejects_malformed_pairs(self):
        for value in ("office", "office=https://a.example;;personal=https://b.example"):
            with self.subTest(value=value), self.assertRaises(RealmValidationError):
                parse_realm_links(value)

    def test_realm_identity_rejects_invalid_colors_and_overlong_notices(self):
        for config in (
            RealmConfig(color="red"),
            RealmConfig(color="#12345g"),
            RealmConfig(notice="x" * 201),
        ):
            with self.subTest(config=config), self.assertRaises(RealmValidationError):
                validate_realm_config(config)

    def test_realm_label_is_limited_to_40_characters(self):
        self.assertEqual(validate_realm_config(RealmConfig(label="x" * 40)).label, "x" * 40)
        with self.assertRaises(RealmValidationError):
            validate_realm_config(RealmConfig(label="x" * 41))

    def test_realm_links_reject_unsafe_or_invalid_destinations(self):
        bad_links = (
            (RealmLink("personal", "http://personal.example"),),
            (RealmLink("personal", "https://user:pass@example.com/"),),
            (RealmLink("personal", "https://example.com/path?token=x"),),
            (RealmLink("personal", "https://example.com/#section"),),
            (RealmLink("office", "https://office.example/"),),
            (RealmLink("bad/name", "https://example.com/"),),
        )
        for links in bad_links:
            with self.subTest(links=links), self.assertRaises(RealmValidationError):
                validate_realm_config(RealmConfig(name="office", links=links))
        local_link = RealmLink("office", "http://localhost:8765/")
        self.assertEqual(validate_realm_config(RealmConfig(links=(local_link,))).links[0], local_link)
        with self.assertRaises(RealmValidationError):
            validate_realm_config(RealmConfig(links=tuple(
                RealmLink(f"other{i}", f"https://other{i}.example/") for i in range(9)
            )))


if __name__ == "__main__":
    unittest.main()
