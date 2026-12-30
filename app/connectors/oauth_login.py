"""One-time OAuth login: python -m app.connectors.oauth_login"""
from google_auth_oauthlib.flow import InstalledAppFlow

from app.config import get_settings
from app.connectors.google_drive import SCOPES


def main() -> None:
    s = get_settings()
    flow = InstalledAppFlow.from_client_secrets_file(str(s.google_oauth_client_file), SCOPES)
    creds = flow.run_local_server(port=0)
    s.google_oauth_token_file.parent.mkdir(parents=True, exist_ok=True)
    s.google_oauth_token_file.touch(mode=0o600)
    s.google_oauth_token_file.write_text(creds.to_json())
    print(f"Saved {s.google_oauth_token_file}. Set DRIVE_AUTH=oauth.")


if __name__ == "__main__":
    main()
