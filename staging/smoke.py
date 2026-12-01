import argparse
import json
from http.cookiejar import CookieJar
import secrets
import subprocess
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen


BASE = "http://127.0.0.1:16767"
FRONTEND = "http://127.0.0.1:13000"
def request(path, payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode() if payload is not None else None
    with urlopen(Request(BASE + path, data=data, headers=headers), timeout=45) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description="Test the staged DeployBuddy web, auth, and Intelligence services.")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--backend-compose", default="backend/compose.yaml")
    parser.add_argument("--staging-compose", default="staging/compose.yaml")
    args = parser.parse_args()
    compose = [
        "docker", "compose", "--env-file", args.env_file,
        "-f", args.backend_compose, "-f", args.staging_compose,
    ]
    with urlopen(FRONTEND + "/ping", timeout=10) as response:
        assert response.read() == b"pong"
    with urlopen(FRONTEND + "/login", timeout=10) as response:
        assert response.status == 200
    assert request("/health")["ok"] is True

    username = "stagecheck_" + secrets.token_hex(8)
    email = username + "@example.invalid"
    password = "Aa1!" + secrets.token_urlsafe(24)
    registered = False
    try:
        signup = request("/api/auth/register", {
            "full_name": "Staging smoke check",
            "username": username,
            "email": email,
            "password": password,
        })
        registered = True
        token = signup["data"]["token"]
        chat = request("/api/chat/", {"title": "Staging smoke check"}, token)
        chat_id = chat["data"]["chat_id"]
        result = request(f"/api/chat/{chat_id}/ask", {
            "content": "What is a deployment provider?",
            "mode": "chat",
        }, token)
        intel = result["data"]["intelligence"]
        assert intel["ok"] is True and intel["mode"] == "chat"
        advisor = request(f"/api/chat/{chat_id}/ask", {
            "content": "Compare deployment options for this Go service.",
            "mode": "advisor",
            "repo": "https://github.com/deploybuddy-dev/deployer",
            "region": "ap-southeast",
            "geography": "Indonesia",
        }, token)["data"]["intelligence"]
        assert advisor["ok"] is True and advisor["mode"] == "advisor"
        assert "gin" in advisor["advisor_summary"]["detected_stack"]
        print("PASS web /ping and /login, backend /health, registration, database writes, Intel chat, and advisor")

        cookies = CookieJar()
        frontend = build_opener(HTTPCookieProcessor(cookies))
        with frontend.open(FRONTEND + "/api/auth/csrf", timeout=10) as response:
            csrf = json.load(response)["csrfToken"]
        query = urlencode({
            "csrfToken": csrf,
            "email": email,
            "password": password,
            "callbackUrl": FRONTEND + f"/chat/{chat_id}",
        }).encode()
        with frontend.open(Request(FRONTEND + "/api/auth/callback/credentials", data=query, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Auth-Return-Redirect": "1",
        }), timeout=20) as response:
            assert response.status == 200
        with frontend.open(FRONTEND + "/api/auth/session", timeout=10) as response:
            session = json.load(response)
            assert (session or {}).get("user", {}).get("email") == email
        with frontend.open(FRONTEND + f"/chat/{chat_id}", timeout=10) as response:
            landing_path = urlparse(response.geturl()).path
            assert landing_path == f"/chat/{chat_id}", f"Signed-in chat redirected to {landing_path}"
        print("PASS frontend credentials login and protected chat")
    finally:
        if registered:
            # Delete only the unique fixture account created above and its FK-linked test chat.
            scrub = f"DELETE FROM users WHERE email = '{email}';"
            subprocess.run(compose + [
                "exec", "-T", "postgres", "psql", "-U", "deploybuddy", "-d", "deploybuddy",
                "-v", "ON_ERROR_STOP=1", "-c", scrub,
            ], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
