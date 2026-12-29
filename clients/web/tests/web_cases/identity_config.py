"""Identity config tests."""

from clients.web.server import (
    create_web_server,
    parse_roles_for_display,
    resolve_bind_config,
    resolve_coordinator_url,
    resolve_identity_config,
)

from .fixtures import ROOT
from .sources import web_server_source


class IdentityConfigCases:
    def test_default_is_dev_for_local_workflow(self):
        config = resolve_identity_config(env={})
        self.assertEqual(config.mode, "dev")
        self.assertIsNone(config.identity_header)
        self.assertIsNone(config.project_claims_header)
        config = resolve_identity_config("dev", env={})
        self.assertEqual(config.mode, "dev")
        self.assertIsNone(config.identity_header)
        self.assertIsNone(config.project_claims_header)

    def test_trusted_mode_aliases_and_default_header(self):
        for value in ("trusted", "trusted-header", "trusted_header", "TRUSTED"):
            with self.subTest(value=value):
                config = resolve_identity_config(value, env={})
                self.assertEqual(config.mode, "trusted-header")
                self.assertEqual(
                    config.identity_header,
                    "X-Authenticated-Subject",
                )
                self.assertEqual(
                    config.project_claims_header,
                    "X-Authenticated-Projects",
                )

    def test_trusted_mode_env_and_cli_header(self):
        config = resolve_identity_config(
            env={
                "AC_WEB_IDENTITY_MODE": "trusted",
                "AC_WEB_IDENTITY_HEADER": "X-Forwarded-User",
            }
        )
        self.assertEqual(config.mode, "trusted-header")
        self.assertEqual(config.identity_header, "X-Forwarded-User")
        self.assertEqual(
            config.project_claims_header,
            "X-Authenticated-Projects",
        )

        config = resolve_identity_config(
            "trusted-header",
            "X-Auth-Request-User",
            env={},
        )
        self.assertEqual(config.identity_header, "X-Auth-Request-User")

        config = resolve_identity_config(
            "trusted-header",
            "x-forwarded-user",
            env={"AC_WEB_IDENTITY_HEADER": "X-Forwarded-User"},
        )
        self.assertEqual(config.identity_header, "x-forwarded-user")

        config = resolve_identity_config(
            env={
                "AC_WEB_IDENTITY_MODE": "trusted-header",
                "AC_WEB_IDENTITY_HEADER": "X-Authenticated-Subject",
                "AC_WEB_PROJECT_CLAIMS_HEADER": "X-Trusted-Projects",
            }
        )
        self.assertEqual(config.project_claims_header, "X-Trusted-Projects")

        config = resolve_identity_config(
            "trusted-header",
            project_claims_header="X-Trusted-Projects",
            env={},
        )
        self.assertEqual(config.project_claims_header, "X-Trusted-Projects")

        config = resolve_identity_config(
            "trusted-header",
            project_claims_header="x-trusted-projects",
            env={"AC_WEB_PROJECT_CLAIMS_HEADER": "X-Trusted-Projects"},
        )
        self.assertEqual(config.project_claims_header, "x-trusted-projects")

        config = resolve_identity_config(
            "trusted-header",
            "X-Custom-Subject",
            env={},
            project_claims_header="X-Custom-Projects",
        )
        self.assertEqual(config.identity_header, "X-Custom-Subject")
        self.assertEqual(config.project_claims_header, "X-Custom-Projects")

    def test_ambiguous_or_unsafe_configuration_is_rejected(self):
        cases = [
            (
                {"mode": "dev", "header": "X-User"},
                "identity header configuration requires trusted-header mode",
            ),
            (
                {"mode": "dev", "header": "X-Authenticated-Subject"},
                "identity header configuration requires trusted-header mode",
            ),
            (
                {"mode": "trusted-header", "header": "X-Actor"},
                "reserved",
            ),
            (
                {"mode": "trusted-header", "header": "X-Node-Id"},
                "reserved",
            ),
            (
                {"mode": "trusted-header", "header": "Content-Type"},
                "reserved",
            ),
            (
                {"mode": "trusted-header", "header": "X-Forwarded-For"},
                "reserved",
            ),
            (
                {"mode": "trusted-header", "header": "X-Authenticated-Projects"},
                "reserved",
            ),
            (
                {"mode": "trusted-header", "header": "bad header"},
                "invalid identity header name",
            ),
            (
                {"mode": "trusted-header", "header": "X-User\r\nEvil"},
                "invalid identity header name",
            ),
            (
                {"mode": "trusted-header", "header": ""},
                "must not be empty",
            ),
            (
                {"mode": "dev", "header": ""},
                "must not be empty",
            ),
            (
                {"mode": "proxy"},
                "unsupported identity mode",
            ),
            (
                {"env": {"AC_WEB_IDENTITY_MODE": ""}},
                "must not be empty",
            ),
            (
                {"env": {"AC_WEB_IDENTITY_HEADER": ""}},
                "must not be empty",
            ),
            (
                {
                    "env": {
                        "AC_WEB_IDENTITY_MODE": "trusted",
                        "AC_WEB_IDENTITY_HEADER": "X-Actor",
                    }
                },
                "reserved",
            ),
            (
                {
                    "mode": "trusted-header",
                    "env": {"AC_WEB_IDENTITY_MODE": "dev"},
                },
                "conflicting identity mode",
            ),
            (
                {
                    "mode": "dev",
                    "env": {"AC_WEB_IDENTITY_MODE": "trusted-header"},
                },
                "conflicting identity mode",
            ),
            (
                {
                    "mode": "trusted-header",
                    "header": "X-User",
                    "env": {"AC_WEB_IDENTITY_HEADER": "X-Other"},
                },
                "conflicting identity header",
            ),
            (
                {
                    "mode": "dev",
                    "env": {"AC_WEB_IDENTITY_HEADER": "X-User"},
                },
                "identity header configuration requires trusted-header mode",
            ),
            (
                {"mode": "dev", "project_claims_header": "X-Authenticated-Projects"},
                "project claims header configuration requires trusted-header mode",
            ),
            (
                {
                    "mode": "dev",
                    "env": {"AC_WEB_PROJECT_CLAIMS_HEADER": "X-Trusted-Projects"},
                },
                "project claims header configuration requires trusted-header mode",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "X-Actor",
                },
                "reserved",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "X-Authenticated-Subject",
                },
                "reserved",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "bad header",
                },
                "invalid project claims header name",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "",
                },
                "must not be empty",
            ),
            (
                {
                    "env": {
                        "AC_WEB_IDENTITY_MODE": "trusted",
                        "AC_WEB_PROJECT_CLAIMS_HEADER": "",
                    }
                },
                "must not be empty",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "X-Trusted-Projects",
                    "env": {"AC_WEB_PROJECT_CLAIMS_HEADER": "X-Other-Projects"},
                },
                "conflicting project claims header",
            ),
            (
                {
                    "mode": "trusted-header",
                    "header": "X-Custom",
                    "project_claims_header": "X-Custom",
                },
                "must be different headers",
            ),
            (
                {
                    "mode": "trusted-header",
                    "env": {
                        "AC_WEB_IDENTITY_HEADER": "X-Custom",
                        "AC_WEB_PROJECT_CLAIMS_HEADER": "x-custom",
                    },
                },
                "must be different headers",
            ),
        ]
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(ValueError, expected):
                    resolve_identity_config(**kwargs)

    def test_group_role_prefix_defaults_and_resolution(self):
        config = resolve_identity_config("trusted-header", env={})
        self.assertEqual(config.group_role_prefix, "role:")
        config = resolve_identity_config(env={})
        self.assertEqual(config.group_role_prefix, "role:")

        config = resolve_identity_config(
            "trusted-header",
            env={"AC_WEB_GROUP_ROLE_PREFIX": "grp:"},
        )
        self.assertEqual(config.group_role_prefix, "grp:")
        config = resolve_identity_config("trusted-header", env={}, group_role_prefix="grp:")
        self.assertEqual(config.group_role_prefix, "grp:")
        config = resolve_identity_config(
            "trusted-header",
            env={"AC_WEB_GROUP_ROLE_PREFIX": "grp:"},
            group_role_prefix="grp:",
        )
        self.assertEqual(config.group_role_prefix, "grp:")
        # Exact/case-sensitive prefixes; CLI and env must agree.
        self.assertEqual(
            resolve_identity_config(
                "trusted-header", env={}, group_role_prefix="R:"
            ).group_role_prefix,
            "R:",
        )
        with self.assertRaisesRegex(ValueError, "conflicting group-role prefix"):
            resolve_identity_config(
                "trusted-header",
                env={"AC_WEB_GROUP_ROLE_PREFIX": "grp:"},
                group_role_prefix="role:",
            )
        with self.assertRaisesRegex(ValueError, "conflicting group-role prefix"):
            resolve_identity_config(
                "trusted-header",
                env={"AC_WEB_GROUP_ROLE_PREFIX": "R:"},
                group_role_prefix="r:",
            )

        # Empty string disables group-role extraction (env or CLI); both empty
        # agree, while empty vs non-empty conflicts.
        config = resolve_identity_config(
            "trusted-header",
            env={"AC_WEB_GROUP_ROLE_PREFIX": ""},
        )
        self.assertEqual(config.group_role_prefix, "")
        config = resolve_identity_config(
            "trusted-header", env={}, group_role_prefix=""
        )
        self.assertEqual(config.group_role_prefix, "")
        config = resolve_identity_config(
            "trusted-header",
            env={"AC_WEB_GROUP_ROLE_PREFIX": ""},
            group_role_prefix="",
        )
        self.assertEqual(config.group_role_prefix, "")
        with self.assertRaisesRegex(ValueError, "conflicting group-role prefix"):
            resolve_identity_config(
                "trusted-header",
                env={"AC_WEB_GROUP_ROLE_PREFIX": ""},
                group_role_prefix="role:",
            )

        # Valid safe prefixes: 1..32 chars from [A-Za-z0-9_.:-].
        for prefix in ("r", "a" * 32, "roles.", "grp-1", "team_1:", "SCP:2"):
            with self.subTest(prefix=prefix):
                self.assertEqual(
                    resolve_identity_config(
                        "trusted-header", env={}, group_role_prefix=prefix
                    ).group_role_prefix,
                    prefix,
                )

    def test_group_role_prefix_validation_and_dev_behavior(self):
        app_js = web_server_source()
        self.assertIn("DEFAULT_GROUP_ROLE_PREFIX", app_js)
        self.assertIn("AC_WEB_GROUP_ROLE_PREFIX", app_js)
        self.assertIn("--group-role-prefix", app_js)
        for env_value in (
            " role:",
            "role: ",
            "role :",
            "role:,",
            "role:[x]",
            "role:{x}",
            "role;",
            "role/",
            "bad prefix",
            "role:\t",
            "\nrole:",
            "a" * 33,
        ):
            with self.subTest(env_value=env_value):
                with self.assertRaisesRegex(ValueError, "invalid group-role prefix"):
                    resolve_identity_config(
                        "trusted-header",
                        env={"AC_WEB_GROUP_ROLE_PREFIX": env_value},
                    )
                with self.assertRaisesRegex(ValueError, "invalid group-role prefix"):
                    resolve_identity_config(
                        "trusted-header",
                        env={},
                        group_role_prefix=env_value,
                    )
                with self.assertRaisesRegex(ValueError, "invalid group-role prefix"):
                    resolve_identity_config(
                        "dev",
                        env={"AC_WEB_GROUP_ROLE_PREFIX": env_value},
                    )
        # Dev mode validates the prefix but ignores it (identity stays dev and
        # extraction is not used); a valid non-default prefix is accepted.
        dev = resolve_identity_config(
            "dev",
            env={"AC_WEB_GROUP_ROLE_PREFIX": "grp:"},
        )
        self.assertEqual(dev.mode, "dev")
        self.assertEqual(dev.group_role_prefix, "grp:")
        self.assertIsNone(dev.identity_header)
        self.assertIsNone(dev.project_claims_header)
        self.assertIsNone(dev.roles_header)

        # Invalid env prefix fails startup resolution without echoing config
        # values in a dangerous way.
        with self.assertRaises(ValueError) as caught:
            resolve_identity_config(
                env={"AC_WEB_GROUP_ROLE_PREFIX": "bad prefix"},
            )
        self.assertIn("AC_WEB_GROUP_ROLE_PREFIX", str(caught.exception))
        self.assertIn("invalid group-role prefix", str(caught.exception))


    def test_bind_and_coordinator_resolution(self):
        self.assertEqual(resolve_bind_config(env={}), ("127.0.0.1", 8081))
        self.assertEqual(
            resolve_bind_config(
                env={"AC_WEB_HOST": "0.0.0.0", "AC_WEB_PORT": "8081"}
            ),
            ("0.0.0.0", 8081),
        )
        self.assertEqual(
            resolve_bind_config(
                "127.0.0.1",
                9001,
                env={"AC_WEB_HOST": "0.0.0.0", "AC_WEB_PORT": "8081"},
            ),
            ("127.0.0.1", 9001),
        )
        for env, message in (
            ({"AC_WEB_PORT": "nope"}, "invalid web port"),
            ({"AC_WEB_PORT": "0"}, "between 1 and 65535"),
            ({"AC_WEB_PORT": "70000"}, "between 1 and 65535"),
            ({"AC_WEB_HOST": "  "}, "host must not be empty"),
        ):
            with self.subTest(env=env):
                with self.assertRaisesRegex(ValueError, message):
                    resolve_bind_config(env=env)

        self.assertEqual(
            resolve_coordinator_url(env={}),
            "http://127.0.0.1:8080",
        )
        self.assertEqual(
            resolve_coordinator_url(
                env={"AC_COORDINATOR_URL": "http://coordinator:8080/"}
            ),
            "http://coordinator:8080",
        )
        self.assertEqual(
            resolve_coordinator_url(
                "http://web:1/",
                env={"AC_COORDINATOR_URL": "http://y:2"},
            ),
            "http://web:1",
        )
        with self.assertRaisesRegex(ValueError, "coordinator URL"):
            resolve_coordinator_url("", env={})

    def test_create_web_server_rejects_ambiguous_configuration(self):
        with self.assertRaisesRegex(
            ValueError,
            "identity header configuration requires trusted-header mode",
        ):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="dev",
                identity_header="X-User",
            )
        with self.assertRaisesRegex(ValueError, "reserved"):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="trusted-header",
                identity_header="X-Actor",
            )
        with self.assertRaisesRegex(
            ValueError,
            "project claims header configuration requires trusted-header mode",
        ):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="dev",
                project_claims_header="X-Authenticated-Projects",
            )
        with self.assertRaisesRegex(ValueError, "must be different headers"):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="trusted-header",
                identity_header="X-Custom",
                project_claims_header="X-Custom",
            )
        with self.assertRaisesRegex(
            ValueError,
            "roles header configuration requires trusted-header mode",
        ):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="dev",
                roles_header="X-Authenticated-Roles",
            )
        with self.assertRaisesRegex(ValueError, "reserved"):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="trusted-header",
                roles_header="X-Authenticated-Subject",
            )
        with self.assertRaisesRegex(ValueError, "must be different headers"):
            create_web_server(
                "http://127.0.0.1:1",
                identity_mode="trusted-header",
                roles_header="X-Custom",
                project_claims_header="X-Custom",
            )
        server = create_web_server(
            "http://127.0.0.1:1",
            port=0,
            identity_mode="trusted-header",
            project_claims_header="X-Trusted-Projects",
            roles_header="X-Trusted-Roles",
        )
        self.addCleanup(server.server_close)
        self.assertEqual(server.identity_mode, "trusted-header")
        self.assertEqual(server.identity_header, "X-Authenticated-Subject")
        self.assertEqual(server.project_claims_header, "X-Trusted-Projects")
        self.assertEqual(server.identity_roles_header, "X-Trusted-Roles")


    def test_roles_header_defaults_env_cli_disable_and_reserved(self):
        config = resolve_identity_config("trusted-header", env={})
        self.assertEqual(config.roles_header, "X-Authenticated-Roles")
        self.assertEqual(
            resolve_identity_config(
                env={
                    "AC_WEB_IDENTITY_MODE": "trusted-header",
                    "AC_WEB_IDENTITY_ROLES_HEADER": "X-Trusted-Roles",
                }
            ).roles_header,
            "X-Trusted-Roles",
        )
        self.assertEqual(
            resolve_identity_config(
                "trusted-header",
                roles_header="X-Cli-Roles",
                env={},
            ).roles_header,
            "X-Cli-Roles",
        )
        self.assertEqual(
            resolve_identity_config(
                "trusted-header",
                roles_header="x-cli-roles",
                env={"AC_WEB_IDENTITY_ROLES_HEADER": "X-CLI-ROLES"},
            ).roles_header,
            "x-cli-roles",
        )
        # Empty or '-' explicitly disables the roles header in trusted mode,
        # mirroring the coordinator's AC_IDENTITY_ROLES_HEADER convention.
        for disabled in ("", "-", "  -  "):
            with self.subTest(disabled=disabled):
                self.assertIsNone(
                    resolve_identity_config(
                        "trusted-header", roles_header=disabled, env={}
                    ).roles_header
                )
                self.assertIsNone(
                    resolve_identity_config(
                        env={
                            "AC_WEB_IDENTITY_MODE": "trusted-header",
                            "AC_WEB_IDENTITY_ROLES_HEADER": disabled,
                        }
                    ).roles_header
                )
        # Dev mode never accepts or trusts roles; disabled/absent is fine.
        for kwargs in (
            {"mode": "dev"},
            {"mode": "dev", "roles_header": "-"},
            {"mode": "dev", "roles_header": ""},
            {"mode": "dev", "env": {"AC_WEB_IDENTITY_ROLES_HEADER": "-"}},
            {"mode": "dev", "env": {"AC_WEB_IDENTITY_ROLES_HEADER": ""}},
        ):
            with self.subTest(kwargs=kwargs):
                config = resolve_identity_config(**kwargs)
                self.assertEqual(config.mode, "dev")
                self.assertIsNone(config.roles_header)

        rejected = [
            (
                {"mode": "dev", "roles_header": "X-Roles"},
                "roles header configuration requires trusted-header mode",
            ),
            (
                {"mode": "dev", "env": {"AC_WEB_IDENTITY_ROLES_HEADER": "X-Roles"}},
                "roles header configuration requires trusted-header mode",
            ),
            (
                {"mode": "trusted-header", "roles_header": "X-Actor"},
                "reserved",
            ),
            (
                {
                    "mode": "trusted-header",
                    "roles_header": "X-Authenticated-Subject",
                },
                "reserved",
            ),
            (
                {
                    "mode": "trusted-header",
                    "roles_header": "X-Authenticated-Projects",
                },
                "reserved",
            ),
            (
                {"mode": "trusted-header", "roles_header": "bad header"},
                "invalid roles header name",
            ),
            (
                {"mode": "trusted-header", "roles_header": "X-User\r\nEvil"},
                "invalid roles header name",
            ),
            (
                {
                    "mode": "trusted-header",
                    "roles_header": "X-Roles",
                    "env": {"AC_WEB_IDENTITY_ROLES_HEADER": "X-Other"},
                },
                "conflicting roles header",
            ),
            (
                {
                    "mode": "trusted-header",
                    "roles_header": "-",
                    "env": {"AC_WEB_IDENTITY_ROLES_HEADER": "X-Roles"},
                },
                "conflicting roles header",
            ),
            (
                {
                    "mode": "trusted-header",
                    "roles_header": "X-Custom",
                    "env": {"AC_WEB_IDENTITY_ROLES_HEADER": "x-custom"},
                },
                None,
            ),
            (
                {
                    "mode": "trusted-header",
                    "header": "X-Custom",
                    "roles_header": "X-Custom",
                },
                "must be different headers",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "X-Custom",
                    "roles_header": "X-Custom",
                },
                "must be different headers",
            ),
            (
                {
                    "mode": "trusted-header",
                    "header": "X-Authenticated-Roles",
                },
                "reserved",
            ),
            (
                {
                    "mode": "trusted-header",
                    "project_claims_header": "X-Authenticated-Roles",
                },
                "reserved",
            ),
        ]
        for kwargs, expected in rejected:
            with self.subTest(kwargs=kwargs):
                if expected is None:
                    self.assertEqual(
                        resolve_identity_config(**kwargs).roles_header,
                        "X-Custom",
                    )
                else:
                    with self.assertRaisesRegex(ValueError, expected):
                        resolve_identity_config(**kwargs)

    def test_parse_roles_for_display_matches_documented_syntax_permissively(self):
        cases = [
            (None, []),
            ("", []),
            ("   ", []),
            ("approver", ["approver"]),
            ("approver, P9:approver ,approver", ["approver", "P9:approver"]),
            ('["approver","P9:approver","approver"]', ["approver", "P9:approver"]),
            ("approver,P9:approver,ops|viewer,pilot+1,team/1,level=2", [
                "approver",
                "P9:approver",
                "ops|viewer",
                "pilot+1",
                "team/1",
                "level=2",
            ]),
            ("", []),
            ("bad role", []),
            ("approver,bad*role", []),
            ("*", []),
            ("x" * 65, []),
            ("a" * 64, ["a" * 64]),
            ("approver,,P9:approver,", ["approver", "P9:approver"]),
            ('["approver", 7]', []),
            ('{"approver": true}', []),
            ("[bad json", []),
            (",".join(f"r{i}" for i in range(65)), []),
            (",".join(["approver"] * 65), []),
            (",".join(f"r{i}" for i in range(64)), [f"r{i}" for i in range(64)]),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(parse_roles_for_display(raw), expected)
