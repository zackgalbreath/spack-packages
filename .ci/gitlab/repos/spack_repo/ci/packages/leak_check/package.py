# Copyright Spack Project Developers. See COPYRIGHT file for details.
#
# SPDX-License-Identifier: (Apache-2.0 OR MIT)

import os
import re

from spack_repo.builtin.build_systems.bundle import BundlePackage

from spack.package import *

# Patterns for environment variable names (any case) that are likely secrets or point
# to secrets. Not audited: passing this check does not mean nothing else leaks.
ENV_SECRETS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r".*TOKEN.*",
        r".*SECRET.*",
        r".*PASSWORD.*",
        r".*PASSWD.*",
        r".*API_KEY.*",
        r".*ACCESS_KEY.*",
        r".*PRIVATE_KEY.*",
        r".*CREDENTIAL.*",
        r"AWS_.*",
        r"GOOGLE_.*",
        r"GCLOUD_.*",
        r"CLOUDSDK_.*",
        r"GCS_.*",
        r"BOTO_CONFIG",
        r"BOTO_PATH",
        r"SSH_AUTH_SOCK",
        r"SSH_AGENT_PID",
        r"GPG_AGENT_INFO",
        r"KRB5CCNAME",
    )
)

# CI variables whose names match ENV_SECRETS but hold no secret
NOT_SECRETS = (
    "OIDC_TOKEN_AUDIENCE",
    "SPACK_CI_DEFER_CREDENTIALS",
    "SPACK_CI_CREDENTIALS_DURATION",
)

# Where runners mount GPG keys; spack's build env unsets CI_GPG_KEY_ROOT (*_ROOT),
# so CI copies it to SPACK_CI_GPG_KEY_DIR
KEY_MOUNTS = ("/mnt/key", "C:\\key")

# Credential files a build could read
CREDENTIAL_FILES = (
    "~/.aws/credentials",
    "~/.docker/config.json",
    "~/.netrc",
    "~/.git-credentials",
)


# Credentials embedded in a URL, e.g. https://gitlab-ci-token:<token>@host
URL_CREDENTIALS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE)


def _has_url_credentials(path, max_size=1 << 20):
    """True if a small, readable file holds credentials in a URL."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > max_size:
            return False
        with open(path, errors="replace") as f:
            return bool(URL_CREDENTIALS.search(f.read()))
    except OSError:
        return False


def _has_secret_keys(gnupghome):
    """True if a GnuPG home holds secret keys."""
    keys_dir = os.path.join(gnupghome, "private-keys-v1.d")
    # only *.key files; gpg-agent also leaves lock files here
    if os.path.isdir(keys_dir) and any(f.endswith(".key") for f in os.listdir(keys_dir)):
        return True
    secring = os.path.join(gnupghome, "secring.gpg")
    return os.path.isfile(secring) and os.path.getsize(secring) > 0


def _readable_files(directory):
    """Files under a directory that this process can read."""
    found = []
    for root, _, files in os.walk(directory):
        found.extend(
            os.path.join(root, f) for f in files if os.access(os.path.join(root, f), os.R_OK)
        )
    return found


class LeakCheck(BundlePackage):
    """Fails to install if secrets leak into the build environment.

    CI must rebuild this package every time (see SPACK_PRUNE_UP_TO_DATE in
    .gitlab-ci.yml), or a cached binary skips the check.

    Note: This package requires that the builtin repo is also in the python path
    """

    homepage = "https://www.spack.io"
    maintainers("kwryankrattiger")

    # This package has the same license as Spack
    license("Apache-2.0 OR MIT")

    version("0.1.0")

    def install(self, *args):
        leaked = []
        # files the build can read but the job can't hide; reported, not failed
        exposed = []

        # names only; never print values
        leaked.extend(
            f"environment variable {var}"
            for var in sorted(os.environ)
            if var.upper() not in NOT_SECRETS and any(p.fullmatch(var) for p in ENV_SECRETS)
        )
        # tokens also hide in URL values, e.g. CI_REPOSITORY_URL
        leaked.extend(
            f"credentials in URL in environment variable {var}"
            for var, value in sorted(os.environ.items())
            if URL_CREDENTIALS.search(value)
        )

        for path in CREDENTIAL_FILES:
            path = os.path.expanduser(path)
            if os.path.isfile(path) and os.access(path, os.R_OK):
                leaked.append(f"credential file {path}")

        # the runner's git config: the clone's, and includes under <project>.tmp
        project_dir = os.environ.get("CI_PROJECT_DIR")
        if project_dir:
            paths = [os.path.join(project_dir, ".git", "config")]
            for root, _, files in os.walk(project_dir + ".tmp"):
                paths.extend(os.path.join(root, f) for f in files)
            leaked.extend(f"credentials in URL in {p}" for p in paths if _has_url_credentials(p))

        # the keyring the build uses must hold no secret keys
        build_home = os.environ.get("SPACK_GNUPGHOME")
        if build_home and _has_secret_keys(build_home):
            leaked.append(f"GPG secret keys in SPACK_GNUPGHOME ({build_home})")

        # the user's own keyring, e.g. on shell runners
        for home in sorted({os.environ.get("GNUPGHOME"), os.path.expanduser("~/.gnupg")} - {None}):
            if home != build_home and _has_secret_keys(home):
                leaked.append(f"GPG secret keys in {home}")

        # the keyring after_script signs with still holds the signing key:
        # Spack's default, or $CI_PROJECT_DIR/.gpg on macOS
        root = os.environ.get("SPACK_ROOT")
        homes = [os.path.join(root, "opt", "spack", "gpg") if root else None]
        homes.append(os.path.join(project_dir, ".gpg") if project_dir else None)
        for home in homes:
            if home and home != build_home and _has_secret_keys(home):
                exposed.append(f"GPG secret keys in {home}")

        key_dir = os.environ.get("SPACK_CI_GPG_KEY_DIR")
        for key_root in set(KEY_MOUNTS) | ({key_dir} if key_dir else set()):
            if os.path.isdir(key_root):
                exposed.extend(f"key file {f}" for f in _readable_files(key_root))

        if exposed:
            tty.warn("Build can read:\n" + "".join(f"\t- {x}\n" for x in sorted(set(exposed))))
        if leaked:
            raise InstallError("Secrets are leaking:\n" + "".join(f"\t- {x}\n" for x in leaked))
