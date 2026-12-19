from secrets import compare_digest, token_urlsafe


COOKIE = "campusdesk_session"
ACCOUNTS = {"admin": ("admin", None), "engineering": ("student", "engineering"), "medicine": ("student", "medicine")}
passwords: dict[str, str] = {}
sessions: dict[str, str | None] = {}


def create_demo_accounts() -> None:
    passwords.update({username: token_urlsafe(12) for username in ACCOUNTS})
    print("CampusDesk local demo accounts (passwords reset on each restart):", flush=True)
    for username, password in passwords.items():
        print(f"  {username}: {password}", flush=True)


def credentials_match(username: str, password: str) -> bool:
    expected = passwords.get(username)
    return expected is not None and compare_digest(password.encode(), expected.encode())


def register_session(username: str | None, token: str | None = None) -> str:
    token = token or token_urlsafe(32)
    sessions[token] = username
    return token
