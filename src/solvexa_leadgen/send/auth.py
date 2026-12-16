"""Gmail OAuth authentication."""

from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from solvexa_leadgen.config import Settings, get_settings

SCOPES = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
)


def get_gmail_service(settings: Settings | None = None) -> Any:
    """Authenticate with Gmail and return the API service."""
    app_settings = settings or get_settings()
    credentials_path = app_settings.gmail_credentials_path
    token_path = app_settings.gmail_token_path
    if not credentials_path.is_file():
        raise FileNotFoundError(
            f"Gmail OAuth credentials file not found: {credentials_path}"
        )

    credentials = None
    if token_path.is_file():
        credentials = Credentials.from_authorized_user_file(
            str(token_path), list(SCOPES)
        )
    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    elif not credentials or not credentials.valid:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(credentials_path), list(SCOPES)
        )
        credentials = flow.run_local_server(port=0)

    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def main() -> None:
    """Run the interactive first-time Gmail authorization flow."""
    get_gmail_service()
    print("Gmail authorization complete; token saved.")


if __name__ == "__main__":
    main()
