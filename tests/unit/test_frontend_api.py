import httpx
import pytest

from frontend.api import APIClient, APIError


def test_managed_request_uses_access_token_and_selected_workspace():
    def respond(request):
        assert request.headers["authorization"] == "Bearer user-token"
        assert request.headers["x-workspace-id"] == "workspace-1"
        assert "x-api-key" not in request.headers
        return httpx.Response(200, json={"documents": []})

    client = APIClient("https://api.example", token="user-token", transport=httpx.MockTransport(respond))
    assert client.request("GET", "/documents", workspace="workspace-1") == {"documents": []}


def test_local_key_is_only_allowed_for_local_api():
    with pytest.raises(ValueError):
        APIClient("https://api.example", local_key="secret")
    def respond(request):
        assert request.headers["x-api-key"] == "secret"
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"status": "ok"})
    client = APIClient("http://127.0.0.1:8000", local_key="secret", transport=httpx.MockTransport(respond))
    assert client.request("GET", "/health") == {"status": "ok"}


@pytest.mark.parametrize("url", ["http://example.com", "https://user:pass@example.com", "https://example.com/path"])
def test_rejects_unsafe_api_urls(url):
    with pytest.raises(ValueError):
        APIClient(url, token="token")


def test_server_errors_do_not_expose_response_or_token():
    def respond(request):
        return httpx.Response(401, text="secret user-token")
    client = APIClient("https://api.example", token="user-token", transport=httpx.MockTransport(respond))
    with pytest.raises(APIError, match="Sign in again") as error:
        client.request("GET", "/me")
    assert "secret" not in str(error.value) and "user-token" not in str(error.value)


def test_redirect_and_connection_failure_are_safe():
    def redirect(request):
        return httpx.Response(307, headers={"location": "https://evil.example/"})
    client = APIClient("https://api.example", token="token", transport=httpx.MockTransport(redirect))
    with pytest.raises(APIError):
        client.request("GET", "/me")

    def timeout(request):
        raise httpx.ConnectTimeout("token")
    client = APIClient("https://api.example", token="token", transport=httpx.MockTransport(timeout))
    with pytest.raises(APIError, match="unavailable") as error:
        client.request("GET", "/me")
    assert "token" not in str(error.value)


def test_upload_uses_raw_file_bytes_and_workspace():
    from frontend.api import upload_document

    def respond(request):
        assert request.content == b"hello"
        assert request.headers["content-type"] == "text/plain"
        assert request.headers["x-filename"] == "notes.txt"
        assert request.headers["x-workspace-id"] == "workspace-1"
        return httpx.Response(202, json={"job_id": "job-1"})

    client = APIClient("https://api.example", token="token", transport=httpx.MockTransport(respond))
    assert upload_document(client, "notes.txt", b"hello", workspace="workspace-1") == {"job_id": "job-1"}
    with pytest.raises(ValueError):
        upload_document(client, "notes.exe", b"hello", workspace="workspace-1")
