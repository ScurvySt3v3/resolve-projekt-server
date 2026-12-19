"""Ensure that the repository's GHCR package is private before and after publication."""

import json
import os
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

phase = sys.argv[1]
if phase not in ("before", "after"):
    sys.exit("Unknown package verification phase")

owner, package = os.environ["GITHUB_REPOSITORY"].split("/")
scope = f"orgs/{owner}" if os.environ.get("OWNER_TYPE") == "Organization" else f"users/{owner}"


def verify_visibility(api_scope):
    endpoint = (
        f"{os.environ['GITHUB_API_URL']}/{api_scope}/packages/container/"
        f"{package.lower()}"
    )
    request = Request(
        endpoint,
        headers={
            "Authorization": "Bearer " + os.environ["GHCR_TOKEN"],
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            metadata = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return False
        sys.exit(f"GHCR package verification failed (HTTP {exc.code})")
    if metadata.get("name", "").lower() != package.lower():
        sys.exit("Unexpected GHCR package")
    if metadata.get("visibility") != "private":
        sys.exit("GHCR package is not private")
    return True


for attempt in range(6):
    visible = verify_visibility(scope)
    if not visible and scope.startswith("users/") and phase == "after":
        visible = verify_visibility("user")
    if visible:
        print("Private GHCR visibility confirmed.")
        break
    if phase == "before":
        print("No public package exists; new GHCR packages default to private.")
        break
    if attempt == 5:
        sys.exit("Could not verify private visibility after publication")
    time.sleep(5)
