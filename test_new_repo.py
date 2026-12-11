#!/usr/bin/env python3
"""Unit tests for new-repo provisioning utility."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch

from new_repo import (
    GiteaClient,
    GitHubClient,
    SecretProvider,
    determine_target,
    main,
    normalize_license,
    parse_args,
    parse_github_target,
    reconfigure_local_remotes,
    redact_sensitive,
    resolve_name_and_org,
)


class TestArgParsing(unittest.TestCase):
    """Test CLI argument parsing and default values."""

    def test_default_arguments(self) -> None:
        with patch("sys.argv", ["new-repo", "sample-project"]):
            args = parse_args()
        self.assertEqual(args.name, "sample-project")
        self.assertIsNone(args.org)
        self.assertIsNone(args.gitea_org)
        self.assertFalse(args.private)
        self.assertEqual(args.license, "unlicense")
        self.assertIsNone(args.template)
        self.assertFalse(args.mirror)
        self.assertFalse(args.no_clone)
        self.assertFalse(args.empty)
        self.assertIsNone(args.as_persona)
        self.assertIsNone(args.gitea_mirror)

    def test_empty_argument(self) -> None:
        with patch("sys.argv", ["new-repo", "sample-project", "--empty", "--no-clone"]):
            args = parse_args()
        self.assertTrue(args.empty)
        self.assertFalse(args.mirror)
        self.assertTrue(args.no_clone)

    def test_parse_args_accepts_short_mirror_flag(self) -> None:
        with patch("sys.argv", ["new-repo", "sample-project", "-m"]):
            args = parse_args()
        self.assertTrue(args.mirror)

    def test_parse_args_accepts_long_mirror_flag(self) -> None:
        with patch("sys.argv", ["new-repo", "sample-project", "--mirror"]):
            args = parse_args()
        self.assertTrue(args.mirror)

    def test_parse_args_rejects_removed_short_no_mirror_flag(self) -> None:
        with (
            patch("sys.argv", ["new-repo", "sample-project", "-M"]),
            patch("sys.stderr", new_callable=io.StringIO),
            self.assertRaises(SystemExit) as ctx,
        ):
            parse_args()
        self.assertEqual(ctx.exception.code, 2)

    def test_parse_args_rejects_removed_long_no_mirror_flag(self) -> None:
        with (
            patch("sys.argv", ["new-repo", "sample-project", "--no-mirror"]),
            patch("sys.stderr", new_callable=io.StringIO),
            self.assertRaises(SystemExit) as ctx,
        ):
            parse_args()
        self.assertEqual(ctx.exception.code, 2)

    def test_as_persona_argument(self) -> None:
        with patch("sys.argv", ["new-repo", "sample-project", "--as", "anneux"]):
            args = parse_args()
        self.assertEqual(args.as_persona, "anneux")

    def test_gitea_mirror_arguments(self) -> None:
        with patch("sys.argv", ["new-repo", "--gitea-mirror"]):
            args = parse_args()
        self.assertEqual(args.gitea_mirror, "")

        with patch(
            "sys.argv",
            ["new-repo", "--gitea-mirror", "https://github.com/octocat/Hello-World"],
        ):
            args = parse_args()
        self.assertEqual(args.gitea_mirror, "https://github.com/octocat/Hello-World")

    def test_omitted_name_defaults_to_none(self) -> None:
        with patch("sys.argv", ["new-repo"]):
            args = parse_args()
        self.assertIsNone(args.name)

    def test_custom_flags(self) -> None:
        with patch(
            "sys.argv",
            [
                "new-repo",
                "open-api",
                "-o",
                "my-gh-org",
                "--gitea-org",
                "homelab",
                "--private",
                "-d",
                "My public API",
                "-l",
                "MIT",
                "-t",
                "template-fastapi",
                "-m",
                "--no-clone",
            ],
        ):
            args = parse_args()
        self.assertEqual(args.name, "open-api")
        self.assertEqual(args.org, "my-gh-org")
        self.assertEqual(args.gitea_org, "homelab")
        self.assertTrue(args.private)
        self.assertEqual(args.description, "My public API")
        self.assertEqual(args.license, "MIT")
        self.assertEqual(args.template, "template-fastapi")
        self.assertTrue(args.mirror)
        self.assertTrue(args.no_clone)
        self.assertIsNone(args.gitea_mirror)


class TestLicenseNormalization(unittest.TestCase):
    """Test license identifier normalization against GitHub's lowercase registry."""

    def test_unlicense_casing_variants(self) -> None:
        self.assertEqual(normalize_license("UNLICENSE"), "unlicense")
        self.assertEqual(normalize_license("unlicense"), "unlicense")
        self.assertEqual(normalize_license("Unlicense"), "unlicense")

    def test_common_licenses_case_insensitivity(self) -> None:
        self.assertEqual(normalize_license("mit"), "mit")
        self.assertEqual(normalize_license("MIT"), "mit")
        self.assertEqual(normalize_license("apache-2.0"), "apache-2.0")
        self.assertEqual(normalize_license("APACHE-2.0"), "apache-2.0")
        self.assertEqual(normalize_license("gpl-3.0"), "gpl-3.0")
        self.assertEqual(normalize_license("bsd-3-clause"), "bsd-3-clause")

    def test_empty_and_whitespace_licenses(self) -> None:
        self.assertEqual(normalize_license(""), "")
        self.assertEqual(normalize_license("   "), "")
        self.assertEqual(normalize_license(None), "")

    def test_unrecognized_license_lowercase(self) -> None:
        self.assertEqual(normalize_license("Custom-Proprietary"), "custom-proprietary")

    def test_github_client_create_repo_normalizes_license(self) -> None:
        client = GitHubClient("kiskaadee", "secret-token")
        with patch.object(client, "_request", return_value={}) as mock_req:
            client.create_repo(
                "my-repo", auto_init=True, license_template="UNLICENSE"
            )
            mock_req.assert_called_once()
            payload = mock_req.call_args[0][2]
            self.assertEqual(payload["license_template"], "unlicense")
            self.assertTrue(payload["auto_init"])

        with patch.object(client, "_request", return_value={}) as mock_req:
            client.create_repo("my-repo-no-license", auto_init=True, license_template="")
            mock_req.assert_called_once()
            payload = mock_req.call_args[0][2]
            self.assertNotIn("license_template", payload)

    def test_gitea_migrate_repo_supports_pull_mirror(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-token")
        with patch.object(client, "_request", return_value={}) as mock_req:
            client.migrate_repo(
                clone_addr="https://github.com/kiskaadee/my-repo.git",
                repo_name="my-repo",
                github_token="gh-secret",
                private=True,
                repo_owner="kiskaadee",
                mirror=True,
            )
            mock_req.assert_called_once()
            payload = mock_req.call_args[0][2]
            self.assertTrue(payload["mirror"])
            self.assertTrue(payload["private"])
            self.assertEqual(payload["service"], "github")


class TestOrganizationAndTargetResolution(unittest.TestCase):
    """Test resolution of repository names, org/repo shorthands, and flat local paths."""

    def test_resolve_name_and_org_variants(self) -> None:
        self.assertEqual(resolve_name_and_org("my-repo", None), ("my-repo", None))
        self.assertEqual(
            resolve_name_and_org("my-repo", "homelab"), ("my-repo", "homelab")
        )
        self.assertEqual(
            resolve_name_and_org("homelab/my-repo", None), ("my-repo", "homelab")
        )
        self.assertEqual(
            resolve_name_and_org("homelab/my-repo", "homelab"), ("my-repo", "homelab")
        )
        self.assertEqual(resolve_name_and_org(None, "homelab"), (None, "homelab"))
        self.assertEqual(resolve_name_and_org(".", "homelab"), (None, "homelab"))

    def test_resolve_name_and_org_conflicts_and_invalid(self) -> None:
        with self.assertRaises(ValueError):
            resolve_name_and_org("org1/my-repo", "org2")
        with self.assertRaises(ValueError):
            resolve_name_and_org("a/b/c", None)
        with self.assertRaises(ValueError):
            resolve_name_and_org("/leading-slash", None)
        with self.assertRaises(ValueError):
            resolve_name_and_org("trailing-slash/", None)

    def test_determine_target_flat_directory_for_org_shorthand(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cwd = Path(tmpdir)
            repo_name, target_dir, is_existing_git, target_org = determine_target(
                "homelab/core", None, cwd=cwd
            )
            self.assertEqual(repo_name, "core")
            self.assertEqual(target_dir, cwd / "core")
            self.assertFalse(is_existing_git)
            self.assertEqual(target_org, "homelab")

    def test_determine_target_inside_matching_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = Path(tmpdir) / "core"
            repo_dir.mkdir()
            (repo_dir / ".git").mkdir()
            repo_name, target_dir, is_existing_git, target_org = determine_target(
                "homelab/core", None, cwd=repo_dir
            )
            self.assertEqual(repo_name, "core")
            self.assertEqual(target_dir, repo_dir)
            self.assertTrue(is_existing_git)
            self.assertEqual(target_org, "homelab")


class TestApiClientOrganizationRouting(unittest.TestCase):
    """Test GiteaClient and GitHubClient organization endpoint routing."""

    def test_gitea_create_repo_personal_vs_org(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-token")
        with patch.object(client, "_request", return_value={}) as mock_req:
            client.create_repo("personal-repo")
            mock_req.assert_called_once()
            self.assertEqual(mock_req.call_args[0][1], "/api/v1/user/repos")

        with patch.object(client, "_request", return_value={}) as mock_req:
            client.create_repo("org-repo", org="homelab")
            mock_req.assert_called_once()
            self.assertEqual(mock_req.call_args[0][1], "/api/v1/orgs/homelab/repos")

    def test_gitea_ensure_org_creates_when_missing(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-token")
        with (
            patch.object(client, "org_exists", return_value=False) as mock_exists,
            patch.object(client, "create_org", return_value={}) as mock_create,
        ):
            created = client.ensure_org("homelab", private=True)
            self.assertTrue(created)
            mock_exists.assert_called_once_with("homelab")
            mock_create.assert_called_once_with("homelab", visibility="private")

    def test_gitea_ensure_org_skips_when_existing(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-token")
        with (
            patch.object(client, "org_exists", return_value=True) as mock_exists,
            patch.object(client, "create_org", return_value={}) as mock_create,
        ):
            created = client.ensure_org("homelab", private=True)
            self.assertFalse(created)
            mock_exists.assert_called_once_with("homelab")
            mock_create.assert_not_called()

    def test_gitea_push_mirror_and_template_and_migrate_owner(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-token")
        with patch.object(client, "_request", return_value={}) as mock_req:
            client.create_push_mirror(
                "core",
                "https://github.com/kiskaadee/core.git",
                "kiskaadee",
                "gh-token",
                owner="homelab",
            )
            self.assertEqual(
                mock_req.call_args[0][1], "/api/v1/repos/homelab/core/push_mirrors"
            )

        with patch.object(client, "_request", return_value={}) as mock_req:
            client.generate_from_template(
                "homelab", "tmpl", "new-service", owner="homelab"
            )
            self.assertEqual(mock_req.call_args[0][2]["owner"], "homelab")

        with patch.object(client, "_request", return_value={}) as mock_req:
            client.migrate_repo(
                "https://github.com/kiskaadee/core.git",
                "core",
                "gh-token",
                repo_owner="homelab",
            )
            self.assertEqual(mock_req.call_args[0][2]["repo_owner"], "homelab")

    def test_github_create_empty_repo_personal_vs_org(self) -> None:
        gh_client = GitHubClient("kiskaadee", "gh-token")
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"{}"
        mock_resp.__enter__.return_value = mock_resp

        with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
            gh_client.create_empty_repo("core")
            req_personal = mock_urlopen.call_args[0][0]
            self.assertEqual(req_personal.full_url, "https://api.github.com/user/repos")

            gh_client.create_empty_repo("core", org="homelab-gh")
            req_org = mock_urlopen.call_args[0][0]
            self.assertEqual(
                req_org.full_url, "https://api.github.com/orgs/homelab-gh/repos"
            )


class TestDotenvLoader(unittest.TestCase):
    """Test parsing of local .env files without external dependencies."""

    def test_load_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dotenv_file = Path(tmpdir) / ".env"
            dotenv_file.write_text(
                "# Sample configuration\n"
                "GITEA_TOKEN=test-token-123\n"
                'GITHUB_TOKEN="gh-token-456"\n'
                "GITEA_USER='custom-user'\n"
                "\n"
                "INVALID_LINE\n"
            )
            loaded = SecretProvider._load_dotenv(dotenv_file)
            self.assertEqual(loaded.get("GITEA_TOKEN"), "test-token-123")
            self.assertEqual(loaded.get("GITHUB_TOKEN"), "gh-token-456")
            self.assertEqual(loaded.get("GITEA_USER"), "custom-user")


class TestGiteaClientUser(unittest.TestCase):
    """Test GiteaClient user inspection methods."""

    def test_gitea_client_get_authenticated_user(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-token")
        with patch.object(client, "_request", return_value={"username": "kiskaadee"}):
            self.assertEqual(client.get_authenticated_user(), "kiskaadee")


class TestSecretResolutionPrecedence(unittest.TestCase):
    """Test deterministic precedence hierarchy for credential discovery."""

    def setUp(self) -> None:
        self.orig_env = os.environ.copy()
        for k in list(os.environ.keys()):
            if k.startswith(("GITEA_", "GITHUB_", "NEW_REPO_", "TEA_", "SECRETS_FILE", "HOMELAB_")):
                del os.environ[k]

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.orig_env)

    def test_resolve_from_direct_env_vars(self) -> None:
        os.environ["GITEA_URL"] = "https://gitea.custom.io"
        os.environ["GITEA_USER"] = "alice"
        os.environ["GITEA_TOKEN"] = "token-alice-env"
        os.environ["GITHUB_USER"] = "alice-gh"
        os.environ["GITHUB_TOKEN"] = "token-alice-gh-env"

        creds = SecretProvider.resolve()
        self.assertEqual(creds.gitea_url, "https://gitea.custom.io")
        self.assertEqual(creds.gitea_user, "alice")
        self.assertEqual(creds.gitea_token, "token-alice-env")
        self.assertEqual(creds.github_user, "alice-gh")
        self.assertEqual(creds.github_token, "token-alice-gh-env")

    def test_resolve_from_local_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dotenv_file = Path(tmpdir) / ".env"
            dotenv_file.write_text(
                "GITEA_URL=https://gitea.dotenv.io\n"
                "GITEA_USER=dotenv-user\n"
                "GITEA_TOKEN=token-dotenv-123\n"
                "GITHUB_USER=dotenv-gh-user\n"
                "GITHUB_TOKEN=token-gh-dotenv-456\n"
            )
            with patch("pathlib.Path.cwd", return_value=Path(tmpdir)), \
                 patch.object(SecretProvider, "_extract_sops_key", return_value=None), \
                 patch.object(SecretProvider, "_extract_gt_token", return_value=None):
                creds = SecretProvider.resolve()
                self.assertEqual(creds.gitea_url, "https://gitea.dotenv.io")
                self.assertEqual(creds.gitea_user, "dotenv-user")
                self.assertEqual(creds.gitea_token, "token-dotenv-123")
                self.assertEqual(creds.github_user, "dotenv-gh-user")
                self.assertEqual(creds.github_token, "token-gh-dotenv-456")

    def test_direct_env_overrides_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dotenv_file = Path(tmpdir) / ".env"
            dotenv_file.write_text(
                "GITEA_TOKEN=dotenv-token\n"
                "GITHUB_TOKEN=dotenv-gh-token\n"
            )
            os.environ["GITEA_TOKEN"] = "env-token-override"
            with patch("pathlib.Path.cwd", return_value=Path(tmpdir)), \
                 patch.object(SecretProvider, "_extract_sops_key", return_value=None), \
                 patch.object(SecretProvider, "_extract_gt_token", return_value=None):
                creds = SecretProvider.resolve()
                self.assertEqual(creds.gitea_token, "env-token-override")
                self.assertEqual(creds.github_token, "dotenv-gh-token")

    def test_resolve_from_default_sops(self) -> None:
        def fake_extract_sops(key_path: list[str], secrets_file: Path) -> str | None:
            if key_path == ["gitea", "token"] or key_path == ["gitea", "api_token"]:
                return "sops-gitea-token"
            if key_path == ["system", "gh_repo_token"]:
                return "sops-github-token"
            return None

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.cwd", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", side_effect=fake_extract_sops),
            patch.object(SecretProvider, "_extract_gt_token", return_value=None),
        ):
            creds = SecretProvider.resolve()
            self.assertEqual(creds.gitea_token, "sops-gitea-token")
            self.assertEqual(creds.github_token, "sops-github-token")
            self.assertEqual(creds.gitea_user, "kiskaadee")

    def test_resolve_from_gt_host_fallback(self) -> None:
        def fake_extract_sops(key_path: list[str], secrets_file: Path) -> str | None:
            if key_path == ["system", "gh_repo_token"]:
                return "sops-github-token"
            return None

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.cwd", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", side_effect=fake_extract_sops),
            patch.object(SecretProvider, "_extract_gt_token", return_value="gt-cli-token"),
        ):
            creds = SecretProvider.resolve()
            self.assertEqual(creds.gitea_token, "gt-cli-token")
            self.assertEqual(creds.github_token, "sops-github-token")

    def test_missing_credentials_exits_cleanly(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.cwd", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", return_value=None),
            patch.object(SecretProvider, "_extract_gt_token", return_value=None),
            self.assertRaises(SystemExit),
        ):
            SecretProvider.resolve()

    def test_resolve_github_only_skips_gitea_token_requirement(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-only-token"
            try:
                os.chdir(tmpdir)
                with patch("subprocess.run") as mock_run:
                    creds = SecretProvider.resolve(require_gitea=False)
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(creds.github_token, "gh-only-token")
            self.assertEqual(creds.gitea_token, "")
            mock_run.assert_not_called()

    def test_resolve_require_gitea_exits_when_only_github_token_present(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-only-token"
            failed_proc = subprocess.CompletedProcess(
                args=["gt"], returncode=1, stdout="", stderr=""
            )
            try:
                os.chdir(tmpdir)
                with (
                    patch("subprocess.run", return_value=failed_proc),
                    patch("sys.stderr", new_callable=io.StringIO),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    SecretProvider.resolve(require_gitea=True)
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(ctx.exception.code, 1)

    def test_resolve_github_only_exits_when_github_token_missing(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            try:
                os.chdir(tmpdir)
                with (
                    patch("subprocess.run") as mock_run,
                    patch("sys.stderr", new_callable=io.StringIO),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    SecretProvider.resolve(require_gitea=False)
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(ctx.exception.code, 1)
            mock_run.assert_not_called()


class TestPersonaIsolation(unittest.TestCase):
    """Test strict persona isolation and non-fallback guarantees."""

    def setUp(self) -> None:
        self.orig_env = os.environ.copy()
        for k in list(os.environ.keys()):
            if k.startswith(("GITEA_", "GITHUB_", "NEW_REPO_", "TEA_", "SECRETS_FILE", "HOMELAB_")):
                del os.environ[k]

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.orig_env)

    def test_persona_resolves_from_persona_sops(self) -> None:
        def fake_sops(key_path: list[str], secrets_file: Path) -> str | None:
            if "anne" in str(secrets_file):
                if key_path in (["gitea", "token"], ["gitea", "api_token"]):
                    return "anne-gitea-token"
                if key_path in (["github", "token"], ["github", "api_token"]):
                    return "anne-github-token"
            return None

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.home", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", side_effect=fake_sops),
            patch.object(SecretProvider, "_extract_gt_token", return_value=None),
        ):
            cfg_dir = Path(tmpdir) / "Config"
            cfg_dir.mkdir()
            (cfg_dir / "secrets.anneux.yaml").write_text("dummy")
            creds = SecretProvider.resolve(as_persona="anneux")
            self.assertEqual(creds.gitea_user, "anneux")
            self.assertEqual(creds.gitea_token, "anne-gitea-token")
            self.assertEqual(creds.github_user, "anneux")
            self.assertEqual(creds.github_token, "anne-github-token")

    def test_persona_missing_fails_and_never_falls_through_to_default_sops(self) -> None:
        def fake_sops(key_path: list[str], secrets_file: Path) -> str | None:
            # Default secrets file has default user's tokens
            if "secrets.yaml" in str(secrets_file) and not any(p in str(secrets_file) for p in ("anne", "unknown")):
                if key_path in (["gitea", "token"], ["gitea", "api_token"]):
                    return "default-root-gitea-token"
                if key_path == ["system", "gh_repo_token"]:
                    return "default-root-gh-token"
            return None

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.home", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", side_effect=fake_sops),
            patch.object(SecretProvider, "_extract_gt_token", return_value="default-gt-token"),
            self.assertRaises(SystemExit),
        ):
            SecretProvider.resolve(as_persona="unknown-agent")

    def test_persona_missing_github_token_does_not_leak_default_gh_token(self) -> None:
        def fake_sops(key_path: list[str], secrets_file: Path) -> str | None:
            if "anne" in str(secrets_file) and key_path in (["gitea", "token"], ["gitea", "api_token"]):
                return "anne-gitea-token"
            if "secrets.yaml" in str(secrets_file) and key_path == ["system", "gh_repo_token"]:
                return "default-root-gh-token"
            return None

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_dir = Path(tmpdir) / "Config"
            cfg_dir.mkdir()
            (cfg_dir / "secrets.anneux.yaml").write_text("dummy")
            with (
                patch("pathlib.Path.home", return_value=Path(tmpdir)),
                patch.object(SecretProvider, "_extract_sops_key", side_effect=fake_sops),
                patch.object(SecretProvider, "_extract_gt_token", return_value=None),
                self.assertRaises(SystemExit),
            ):
                SecretProvider.resolve(as_persona="anneux")

    def test_persona_does_not_use_conflicting_gitea_user_env(self) -> None:
        os.environ["GITEA_USER"] = "kiskaadee"
        os.environ["GITEA_TOKEN"] = "token-for-kiskaadee"

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.home", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", return_value=None),
            patch.object(SecretProvider, "_extract_gt_token", return_value=None),
            self.assertRaises(SystemExit),
        ):
            SecretProvider.resolve(as_persona="anneux")

    def test_persona_resolves_from_persona_env_token(self) -> None:
        os.environ["GITEA_TOKEN_ANNEUX"] = "anne-env-token"
        os.environ["GITHUB_TOKEN_ANNEUX"] = "anne-gh-env-token"

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch("pathlib.Path.home", return_value=Path(tmpdir)),
            patch.object(SecretProvider, "_extract_sops_key", return_value=None),
            patch.object(SecretProvider, "_extract_gt_token", return_value=None),
        ):
            creds = SecretProvider.resolve(as_persona="anneux")
            self.assertEqual(creds.gitea_token, "anne-env-token")
            self.assertEqual(creds.github_token, "anne-gh-env-token")
            self.assertEqual(creds.gitea_user, "anneux")
            self.assertEqual(creds.github_user, "anneux")

    def test_persona_github_only_skips_gitea_token_requirement(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN_ANNEUX"] = "anne-gh-only-token"
            try:
                os.chdir(tmpdir)
                with patch("subprocess.run") as mock_run:
                    creds = SecretProvider.resolve(
                        as_persona="anneux", require_gitea=False
                    )
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(creds.github_token, "anne-gh-only-token")
            self.assertEqual(creds.gitea_token, "")
            mock_run.assert_not_called()

    def test_persona_github_only_exits_without_root_sops_fallback(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            cfg_dir = Path(tmpdir) / "Config"
            cfg_dir.mkdir()
            (cfg_dir / "secrets.yaml").write_text("dummy")

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                if "secrets.yaml" in " ".join(cmd):
                    return subprocess.CompletedProcess(
                        args=cmd, returncode=0, stdout="default-root-gh-token\n", stderr=""
                    )
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="", stderr=""
                )

            try:
                os.chdir(tmpdir)
                with (
                    patch("subprocess.run", side_effect=fake_run) as mock_run,
                    patch("sys.stderr", new_callable=io.StringIO),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    SecretProvider.resolve(as_persona="anneux", require_gitea=False)
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(ctx.exception.code, 1)
            mock_run.assert_not_called()


class TestTokenRedaction(unittest.TestCase):
    """Test scrubbing and redaction of sensitive credentials on error paths."""

    def test_redact_sensitive_scrubs_embedded_url_credentials(self) -> None:
        raw = "Connection failed to https://alice:secret-token-12345@gitea.local/api/v1/user"
        redacted = redact_sensitive(raw)
        self.assertNotIn("secret-token-12345", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_redact_sensitive_scrubs_explicit_values(self) -> None:
        raw = "API error: token token-xyz-98765 is invalid"
        redacted = redact_sensitive(raw, "token-xyz-98765")
        self.assertNotIn("token-xyz-98765", redacted)
        self.assertEqual(redacted, "API error: token [REDACTED] is invalid")

    def test_gitea_client_redacts_token_in_http_error(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "secret-gitea-token-999")
        error_body = b'{"message": "Unauthorized with secret-gitea-token-999"}'
        mock_http_error = urllib.error.HTTPError(
            url="https://gitea.local/api/v1/user",
            code=401,
            msg="Unauthorized with secret-gitea-token-999",
            hdrs=Message(),
            fp=io.BytesIO(error_body),
        )
        with patch("urllib.request.urlopen", side_effect=mock_http_error), \
             self.assertRaises(RuntimeError) as ctx:
            client._request("GET", "/api/v1/user")

        self.assertNotIn("secret-gitea-token-999", str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

    def test_github_client_redacts_token_in_http_error(self) -> None:
        client = GitHubClient("kiskaadee", "secret-github-token-888")
        error_body = b'{"message": "Bad credentials for secret-github-token-888"}'
        mock_http_error = urllib.error.HTTPError(
            url="https://api.github.com/user/repos",
            code=401,
            msg="Unauthorized for secret-github-token-888",
            hdrs=Message(),
            fp=io.BytesIO(error_body),
        )
        with patch("urllib.request.urlopen", side_effect=mock_http_error), \
             self.assertRaises(RuntimeError) as ctx:
            client.create_empty_repo("test-repo")

        self.assertNotIn("secret-github-token-888", str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

    def test_gitea_client_redacts_push_mirror_remote_password(self) -> None:
        client = GiteaClient("https://gitea.local", "kiskaadee", "gitea-token")
        error_body = b'{"message": "Mirror failed using remote password super-secret-pass-777"}'
        mock_http_error = urllib.error.HTTPError(
            url="https://gitea.local/api/v1/repos/kiskaadee/myrepo/push_mirrors",
            code=400,
            msg="Mirror failed",
            hdrs=Message(),
            fp=io.BytesIO(error_body),
        )
        with patch("urllib.request.urlopen", side_effect=mock_http_error), \
             self.assertRaises(RuntimeError) as ctx:
            client.create_push_mirror(
                repo_name="myrepo",
                remote_address="https://github.com/myorg/myrepo.git",
                remote_username="ghuser",
                remote_password="super-secret-pass-777",
            )

        self.assertNotIn("super-secret-pass-777", str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))


class TestCLIHelpWithoutTea(unittest.TestCase):
    """Test CLI help executes without tea dependency."""

    def test_help_executes_without_tea(self) -> None:
        res = subprocess.run(
            ["python3", "new_repo.py", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0)
        self.assertNotIn("tea login", res.stdout)



class TestTargetParsing(unittest.TestCase):
    """Test parsing of GitHub target URLs, SSH remotes, and shorthands."""

    def test_parse_https_url(self) -> None:
        dummy_dir = Path("/nonexistent/dir")
        name, owner, url = parse_github_target(
            "https://github.com/octocat/Hello-World", dummy_dir
        )
        self.assertEqual(name, "Hello-World")
        self.assertEqual(owner, "octocat")
        self.assertEqual(url, "https://github.com/octocat/Hello-World.git")

    def test_parse_https_url_with_git_suffix(self) -> None:
        dummy_dir = Path("/nonexistent/dir")
        name, owner, url = parse_github_target(
            "https://github.com/octocat/Hello-World.git", dummy_dir
        )
        self.assertEqual(name, "Hello-World")
        self.assertEqual(owner, "octocat")
        self.assertEqual(url, "https://github.com/octocat/Hello-World.git")

    def test_parse_ssh_url(self) -> None:
        dummy_dir = Path("/nonexistent/dir")
        name, owner, url = parse_github_target(
            "git@github.com:octocat/Hello-World.git", dummy_dir
        )
        self.assertEqual(name, "Hello-World")
        self.assertEqual(owner, "octocat")
        self.assertEqual(url, "https://github.com/octocat/Hello-World.git")

    def test_parse_shorthand(self) -> None:
        dummy_dir = Path("/nonexistent/dir")
        name, owner, url = parse_github_target("octocat/Hello-World", dummy_dir)
        self.assertEqual(name, "Hello-World")
        self.assertEqual(owner, "octocat")
        self.assertEqual(url, "https://github.com/octocat/Hello-World.git")

    def test_parse_invalid_target_raises_value_error(self) -> None:
        dummy_dir = Path("/nonexistent/dir")
        with self.assertRaises(ValueError):
            parse_github_target("not-a-repo", dummy_dir)

    def test_auto_detect_outside_git_repo_raises_runtime_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, self.assertRaises(RuntimeError):
            parse_github_target(None, Path(tmpdir))

    def test_auto_detect_inside_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir)
            subprocess.run(
                ["git", "init", "-b", "main"],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    "git",
                    "remote",
                    "add",
                    "origin",
                    "git@github.com:myorg/cool-project.git",
                ],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            name, owner, url = parse_github_target("", repo_path)
            self.assertEqual(name, "cool-project")
            self.assertEqual(owner, "myorg")
            self.assertEqual(url, "https://github.com/myorg/cool-project.git")


class TestReconfigureLocalRemotes(unittest.TestCase):
    """Test reconfiguring local git remotes on migration."""

    def test_reconfigure_remotes_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir)
            subprocess.run(
                ["git", "init", "-b", "main"],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test User"],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    "git",
                    "remote",
                    "add",
                    "origin",
                    "https://github.com/octocat/Hello-World.git",
                ],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            # Create a dummy commit
            (repo_path / "README.md").write_text("# Hello World\n")
            subprocess.run(
                ["git", "add", "."], cwd=repo_path, check=True, capture_output=True
            )
            subprocess.run(
                ["git", "commit", "-m", "Initial commit"],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )

            # Execute reconfiguration
            gitea_target = "git@gitea.local:kiskaadee/Hello-World.git"
            reconfigure_local_remotes(repo_path, gitea_target)

            # Check that origin is now gitea
            origin_url = subprocess.check_output(
                ["git", "remote", "get-url", "origin"],
                cwd=repo_path,
                text=True,
            ).strip()
            self.assertEqual(origin_url, gitea_target)

            # Check that github is now previous origin
            github_url = subprocess.check_output(
                ["git", "remote", "get-url", "github"],
                cwd=repo_path,
                text=True,
            ).strip()
            self.assertEqual(github_url, "https://github.com/octocat/Hello-World.git")


class TestOptInGiteaMirrorOrchestration(unittest.TestCase):
    """Test main() orchestration at the external HTTP/OS boundary."""

    def setUp(self) -> None:
        self.orig_env = os.environ.copy()
        for k in list(os.environ.keys()):
            if k.startswith(
                (
                    "GITEA_",
                    "GITHUB_",
                    "NEW_REPO_",
                    "TEA_",
                    "SECRETS_FILE",
                    "HOMELAB_",
                    "PERSONA_SECRETS_FILE",
                )
            ):
                del os.environ[k]

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.orig_env)

    @staticmethod
    def _json_response(payload: dict[str, object], status: int = 200) -> MagicMock:
        resp = MagicMock()
        resp.status = status
        resp.read.return_value = json.dumps(payload).encode("utf-8")
        resp.__enter__.return_value = resp
        return resp

    @staticmethod
    def _decode_json_body(req: urllib.request.Request) -> dict[str, object]:
        assert isinstance(req.data, bytes), f"Expected bytes body, got {type(req.data)}"
        return json.loads(req.data.decode("utf-8"))

    def test_default_creation_calls_only_github(self) -> None:
        orig_cwd = os.getcwd()
        recorded_requests: list[urllib.request.Request] = []

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            recorded_requests.append(req)
            if req.full_url == "https://api.github.com/user/repos":
                return self._json_response(
                    {
                        "owner": {"login": "kiskaadee"},
                        "ssh_url": "git@github.com:kiskaadee/gh-only.git",
                        "html_url": "https://github.com/kiskaadee/gh-only",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-only-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            os.environ["GITEA_URL"] = "https://gitea.local"
            try:
                os.chdir(tmpdir)
                with (
                    patch("sys.argv", ["new-repo", "gh-only", "--no-clone"]),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        self.assertEqual(
            [r.full_url for r in recorded_requests],
            ["https://api.github.com/user/repos"],
        )

    def test_mirror_flag_provisions_gitea_pull_mirror(self) -> None:
        orig_cwd = os.getcwd()
        recorded_requests: list[urllib.request.Request] = []

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            recorded_requests.append(req)
            if req.full_url == "https://api.github.com/user/repos":
                return self._json_response(
                    {
                        "owner": {"login": "kiskaadee"},
                        "ssh_url": "git@github.com:kiskaadee/mirrored.git",
                        "html_url": "https://github.com/kiskaadee/mirrored",
                    }
                )
            if req.full_url == "https://gitea.local/api/v1/user":
                return self._json_response({"username": "kiskaadee"})
            if req.full_url == "https://gitea.local/api/v1/repos/migrate":
                return self._json_response(
                    {
                        "owner": {"username": "kiskaadee"},
                        "html_url": "https://gitea.local/kiskaadee/mirrored",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            os.environ["GITEA_URL"] = "https://gitea.local"
            os.environ["GITEA_USER"] = "kiskaadee"
            os.environ["GITEA_TOKEN"] = "gitea-token"
            try:
                os.chdir(tmpdir)
                with (
                    patch("sys.argv", ["new-repo", "mirrored", "--mirror", "--no-clone"]),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        migrate_reqs = [
            r
            for r in recorded_requests
            if r.full_url == "https://gitea.local/api/v1/repos/migrate"
        ]
        self.assertEqual(len(migrate_reqs), 1)
        body = self._decode_json_body(migrate_reqs[0])
        self.assertTrue(body["mirror"])
        self.assertEqual(body["service"], "github")
        self.assertEqual(body["clone_addr"], "https://github.com/kiskaadee/mirrored.git")
        self.assertEqual(body["repo_name"], "mirrored")

    def test_gitea_org_without_mirror_emits_stderr_warning(self) -> None:
        orig_cwd = os.getcwd()

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            if req.full_url == "https://api.github.com/user/repos":
                return self._json_response(
                    {
                        "owner": {"login": "kiskaadee"},
                        "ssh_url": "git@github.com:kiskaadee/gh-only.git",
                        "html_url": "https://github.com/kiskaadee/gh-only",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        stderr_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-only-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            try:
                os.chdir(tmpdir)
                with (
                    patch(
                        "sys.argv",
                        ["new-repo", "gh-only", "--gitea-org", "homelab", "--no-clone"],
                    ),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                    patch("sys.stderr", stderr_buf),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        self.assertIn("Ignoring --gitea-org", stderr_buf.getvalue())

    def test_gitea_org_without_mirror_skips_gitea_requests(self) -> None:
        orig_cwd = os.getcwd()
        recorded_urls: list[str] = []

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            recorded_urls.append(req.full_url)
            if req.full_url == "https://api.github.com/user/repos":
                return self._json_response(
                    {
                        "owner": {"login": "kiskaadee"},
                        "ssh_url": "git@github.com:kiskaadee/gh-only.git",
                        "html_url": "https://github.com/kiskaadee/gh-only",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-only-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            try:
                os.chdir(tmpdir)
                with (
                    patch(
                        "sys.argv",
                        ["new-repo", "gh-only", "--gitea-org", "homelab", "--no-clone"],
                    ),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                    patch("sys.stderr", new_callable=io.StringIO),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        self.assertEqual(recorded_urls, ["https://api.github.com/user/repos"])

    def test_whitespace_gitea_org_without_mirror_does_not_warn(self) -> None:
        orig_cwd = os.getcwd()

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            if req.full_url == "https://api.github.com/user/repos":
                return self._json_response(
                    {
                        "owner": {"login": "kiskaadee"},
                        "ssh_url": "git@github.com:kiskaadee/gh-only.git",
                        "html_url": "https://github.com/kiskaadee/gh-only",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        stderr_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-only-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            try:
                os.chdir(tmpdir)
                with (
                    patch(
                        "sys.argv",
                        ["new-repo", "gh-only", "--gitea-org", "   ", "--no-clone"],
                    ),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                    patch("sys.stderr", stderr_buf),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        self.assertNotIn("Ignoring --gitea-org", stderr_buf.getvalue())

    def test_bare_gitea_mirror_flag_provisions_pull_mirror_from_local_origin(
        self,
    ) -> None:
        orig_cwd = os.getcwd()
        recorded_requests: list[urllib.request.Request] = []

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            recorded_requests.append(req)
            if req.full_url == "https://gitea.local/api/v1/user":
                return self._json_response({"username": "kiskaadee"})
            if req.full_url == "https://gitea.local/api/v1/repos/kiskaadee/Hello-World":
                raise urllib.error.HTTPError(
                    url=req.full_url,
                    code=404,
                    msg="Not Found",
                    hdrs=Message(),
                    fp=None,
                )
            if req.full_url == "https://gitea.local/api/v1/repos/migrate":
                return self._json_response(
                    {
                        "owner": {"username": "kiskaadee"},
                        "html_url": "https://gitea.local/kiskaadee/Hello-World",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir) / "Hello-World"
            repo_path.mkdir()
            subprocess.run(
                ["git", "init", "-b", "main"],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    "git",
                    "remote",
                    "add",
                    "origin",
                    "git@github.com:octocat/Hello-World.git",
                ],
                cwd=repo_path,
                check=True,
                capture_output=True,
            )

            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            os.environ["GITEA_URL"] = "https://gitea.local"
            os.environ["GITEA_USER"] = "kiskaadee"
            os.environ["GITEA_TOKEN"] = "gitea-token"
            try:
                os.chdir(repo_path)
                with (
                    patch("sys.argv", ["new-repo", "--gitea-mirror"]),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        migrate_reqs = [
            r
            for r in recorded_requests
            if r.full_url == "https://gitea.local/api/v1/repos/migrate"
        ]
        self.assertEqual(len(migrate_reqs), 1)
        body = self._decode_json_body(migrate_reqs[0])
        self.assertTrue(body["mirror"])
        self.assertEqual(
            body["clone_addr"], "https://github.com/octocat/Hello-World.git"
        )
        self.assertEqual(body["repo_name"], "Hello-World")

    def test_explicit_gitea_mirror_url_creates_pull_mirror(self) -> None:
        orig_cwd = os.getcwd()
        recorded_requests: list[urllib.request.Request] = []

        def fake_urlopen(req: urllib.request.Request) -> MagicMock:
            recorded_requests.append(req)
            if req.full_url == "https://gitea.local/api/v1/user":
                return self._json_response({"username": "kiskaadee"})
            if req.full_url == "https://gitea.local/api/v1/repos/kiskaadee/Hello-World":
                raise urllib.error.HTTPError(
                    url=req.full_url,
                    code=404,
                    msg="Not Found",
                    hdrs=Message(),
                    fp=None,
                )
            if req.full_url == "https://gitea.local/api/v1/repos/migrate":
                return self._json_response(
                    {
                        "owner": {"username": "kiskaadee"},
                        "html_url": "https://gitea.local/kiskaadee/Hello-World",
                    }
                )
            raise AssertionError(f"Unexpected HTTP call: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["HOME"] = tmpdir
            os.environ["GITHUB_TOKEN"] = "gh-token"
            os.environ["GITHUB_USER"] = "kiskaadee"
            os.environ["GITEA_URL"] = "https://gitea.local"
            os.environ["GITEA_USER"] = "kiskaadee"
            os.environ["GITEA_TOKEN"] = "gitea-token"
            try:
                os.chdir(tmpdir)
                with (
                    patch(
                        "sys.argv",
                        [
                            "new-repo",
                            "--gitea-mirror",
                            "https://github.com/octocat/Hello-World",
                        ],
                    ),
                    patch("urllib.request.urlopen", side_effect=fake_urlopen),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    main()
            finally:
                os.chdir(orig_cwd)

        migrate_reqs = [
            r
            for r in recorded_requests
            if r.full_url == "https://gitea.local/api/v1/repos/migrate"
        ]
        self.assertEqual(len(migrate_reqs), 1)
        body = self._decode_json_body(migrate_reqs[0])
        self.assertTrue(body["mirror"])
        self.assertEqual(
            body["clone_addr"], "https://github.com/octocat/Hello-World.git"
        )


if __name__ == "__main__":
    unittest.main()
