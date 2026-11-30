"""Helper script for securely pushing binaries to the build cache.

All credential configuration is done in memory. No credentials are written to disk or
held in the parent environment.
"""

import hashlib
import os
import subprocess
import sys
import urllib.request

import spack.util.gpg as gpg_util
from spack.main import SpackCommand

buildcache = SpackCommand("buildcache")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def oidc_setup() -> None:
    """Get the credentials from OIDC provider."""

    # Download the pre_build script (aptly named for running after the build)
    project = "spack/spack-infrastructure"
    commit = "9c59923edd78916001da86b350fb7f6bc4a607f1"
    print(f"Fetching OIDC Setup Script from {project}@{commit}")
    info = urllib.request.urlretrieve(
        f"https://raw.githubusercontent.com/{project}/{commit}/scripts/gitlab_runner_pre_build/pre_build.py",
    )
    if not info:
        raise Exception("Failed to download OIDC setup script.")

    script = info[0]
    expected_sha256 = "30171ad6c4385cb41c18fdac479c0ed3623ea687cc59a813754ec3b29199e6fd"
    actual_sha256 = sha256_file(script)

    print(f"    Expected: {expected_sha256}")
    print(f"    Acutal: {actual_sha256}")
    if actual_sha256 != expected_sha256:
        raise Exception("Bad sha256 for OIDC setup script.")

    proc = subprocess.run([sys.executable, script], capture_output=True, check=True)

    for envvar in proc.stdout.decode().split("\n"):
        envvar = envvar.strip()
        if not envvar:
            continue

        if envvar.startswith("#"):
            continue

        name, _, value = envvar.partition("=")
        if not value:
            continue

        value = value.strip('"').strip("'")
        # Set the value to the unquoted string
        os.environ[name] = value


if __name__ == "__main__":
    oidc_setup()

    require_signing = os.environ.get("SPACK_REQUIRE_SIGNING")
    spechash = os.environ["SPACK_JOB_SPEC_DAG_HASH"]
    if len(gpg_util.signing_keys()) == 1:
        signed = "--signed"
    else:
        signed = "--unsigned"
    print(
        buildcache(
            "push",
            "--only",
            "package",
            "--allow-missing",
            "--private",
            signed,
            "buildcache-destination",
            f"/{spechash}",
        )
    )
