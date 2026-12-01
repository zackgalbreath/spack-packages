"""Helper script for securely pushing binaries to the build cache.

All credential configuration is done in memory. No credentials are written to disk or
held in the parent environment.
"""

import hashlib
import logging
import os
import re
import subprocess
import sys
import urllib.request
from typing import Dict, Optional

import spack.util.gpg as gpg_util
from spack.main import SpackCommand

SETENV_PREFIX = re.compile(r"^(export |\$[Ee]nv:)")

buildcache = SpackCommand("buildcache")


def sha256_file(path):
    """Compute the sha256 of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_oidc_credentials(credentials: str) -> Dict[str, str]:
    """Parse a simplified dotenv formatted file."""
    creds: Dict[str, str] = {}
    for line in credentials.splitlines():
        line = line.strip()
        if not line:
            continue

        if line.startswith("#"):
            continue

        line = SETENV_PREFIX.sub("", line)

        name, sep, value = line.partition("=")
        if not sep:
            continue

        # Set the value to the unquoted string
        creds[name] = value.strip().strip('"').strip("'")
    return creds


# Info for pre_build script (aptly named for running after the build)
class OIDCSetupScript:
    def __init__(self):
        self.project = "spack/spack-infrastructure"
        self.commit = "8a5b107a7ef2a89c0fe023910c151e1ba62201d8"
        self.path = "scripts/gitlab_runner_pre_build/pre_build.py"
        self.sha256 = "918f6c0a41f92a758c1939d06cceb6164b88956ce80da43a04730ea8df00b685"
        self.url = f"https://raw.githubusercontent.com/{self.project}/{self.commit}/{self.path}"

        self.script: Optional[str] = None

    def verify(self, script_file: str):
        actual_sha256 = sha256_file(script_file)
        logging.debug(f"    Expected: {self.sha256}")
        logging.debug(f"    Acutal: {actual_sha256}")
        if actual_sha256 != self.sha256:
            raise Exception("Bad sha256 for OIDC setup script.")

    def fetch(self) -> None:
        """Fetch the OIDC setup script."""
        logging.info(f"Fetching OIDC Setup Script from {self.project}@{self.commit}")
        self.script, _ = urllib.request.urlretrieve(self.url)
        self.verify(self.script)

    def run(self, *args) -> Dict[str, str]:
        if not self.script:
            self.fetch()
        proc = subprocess.run(
            [sys.executable, self.script, *args], stdout=subprocess.PIPE, check=True
        )
        return parse_oidc_credentials(proc.stdout.decode())


def oidc_setup() -> None:
    """Get the credentials from OIDC provider."""
    script = OIDCSetupScript()
    oidc_credentials = script.run("--no-defer")

    if "AWS_ACCESS_KEY_ID" not in oidc_credentials:
        raise Exception("Missing AWS access keys required for upload.")
    os.environ.update(oidc_credentials)

    logging.info("OIDC Credentials configured")


def signing_flag() -> str:
    """Get the signing flag."""
    if len(gpg_util.signing_keys()) == 1:
        logging.info("Binary signing enabled.")
        return "--signed"
    else:
        require_signing = os.environ.get("SPACK_REQUIRE_SIGNING", "").lower() == "true"
        if require_signing:
            raise Exception("Signing is required but no signing keys were found.")

        logging.info("Binary signing disabled.")
        return "--unsigned"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    # Only attempt to push if the build job succeeded
    status = os.environ.get("CI_JOB_STATUS")
    if status != "success":
        logging.info(f"Job status is {status}, not pushing")
        sys.exit(0)

    # Determine whether to push signed or unsigned
    signing = signing_flag()

    # Configure OIDC credentials
    oidc_setup()

    # Get the spec hash fromi this job to push to the cache
    spechash = os.environ["SPACK_JOB_SPEC_DAG_HASH"]
    print(
        buildcache(
            "push",
            "--only",
            "package",
            "--allow-missing",
            "--private",
            signing,
            "buildcache-destination",
            f"/{spechash}",
        )
    )
