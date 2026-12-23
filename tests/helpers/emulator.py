"""Connection settings for AWS Emulator (https://github.com/aws/aws-emulator)."""

import configparser
import os
from pathlib import Path
from typing import Any

PORT = os.getenv("EMULATOR_PORT", "9297")
HOME = Path(os.getenv("EMULATOR_HOME", Path(__file__).parents[2] / ".emulator"))
# Tables are isolated per region: use another one to run two suites in parallel.
# Opt-in regions such as eu-south-1 are refused, as on AWS.
REGION = os.getenv("EMULATOR_REGION", "eu-west-1")


def client_kwargs() -> dict[str, Any]:
    """
    Explicit endpoint, credentials and CA for boto3 and aiobotocore clients.

    Nothing comes from the default AWS chain, so tests can never reach a real account.
    """
    files = HOME / PORT
    credentials = configparser.ConfigParser()
    if not credentials.read(files / "emulator_credentials"):
        raise RuntimeError(f"No AWS Emulator in {files}. Run: docker compose up -d --build --wait")
    profile = credentials["default"]
    return {
        "endpoint_url": f"https://127.0.0.1:{PORT}",
        "region_name": REGION,
        "aws_access_key_id": profile["aws_access_key_id"],
        "aws_secret_access_key": profile["aws_secret_access_key"],
        "aws_session_token": profile.get("aws_session_token"),
        "verify": str(files / "ca.pem"),
    }
