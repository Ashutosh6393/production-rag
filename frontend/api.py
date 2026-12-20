from pathlib import PurePath
from urllib.parse import urlsplit

import httpx


class APIError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class APIClient:
    def __init__(self, base_url: str, *, token: str = "", local_key: str = "", transport=None):
        parts = urlsplit(base_url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password
                or parts.path not in ("", "/") or parts.query or parts.fragment
                or (parts.scheme == "http" and not local) or (local_key and not local)
                or bool(token) == bool(local_key)):
            raise ValueError("Invalid API connection settings.")
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {"X-API-Key": local_key}
        self.transport = transport

    def request(self, method: str, path: str, *, workspace: str | None = None, **kwargs):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Invalid API path.")
        headers = dict(self.headers)
        if workspace:
            headers["X-Workspace-ID"] = workspace
        try:
            with httpx.Client(base_url=self.base_url, headers=headers, timeout=90, follow_redirects=False,
                              transport=self.transport) as client:
                response = client.request(method, path, **kwargs)
        except httpx.HTTPError:
            raise APIError("The app service is unavailable.") from None
        if response.status_code == 401:
            raise APIError("Sign in again.", 401)
        if response.status_code == 403:
            raise APIError("You do not have access to do that.", 403)
        if response.status_code in (409, 413):
            try:
                detail = response.json().get("detail")
            except (ValueError, AttributeError):
                detail = None
            messages = {
                "Document exceeds the upload size limit.": "File exceeds the upload size limit.",
                "PDF exceeds the page limit.": "PDF exceeds the page limit.",
                "An upload is already in progress for this document.": "This document already has an upload in progress.",
                "There is no failed upload to retry.": "There is no failed upload to retry.",
                "The saved file is unavailable. Choose a replacement file.":
                    "The saved file is unavailable. Choose a replacement file.",
            }
            fallback = ("Upload rejected by a file or page limit." if response.status_code == 413
                        else "This action is unavailable right now. Refresh the page and try again.")
            raise APIError(messages.get(detail, fallback) if isinstance(detail, str) else fallback, response.status_code)
        if not 200 <= response.status_code < 300:
            raise APIError("The request could not be completed.", response.status_code)
        if response.status_code == 204 or (response.status_code == 202 and not response.content):
            return None
        try:
            return response.json()
        except ValueError:
            raise APIError("The app service returned an invalid response.") from None


def upload_document(
    client: APIClient, filename: str, content: bytes, *, workspace: str | None, document_id: str | None = None,
):
    types = {".pdf": "application/pdf", ".txt": "text/plain", ".html": "text/html", ".htm": "text/html",
             ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    suffix = PurePath(filename).suffix.lower()
    if suffix not in types or not filename.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in filename):
        raise ValueError("Use a supported file with a simple filename.")
    path = "/documents" if document_id is None else f"/documents/{document_id}/versions"
    return client.request("POST", path, workspace=workspace, content=content,
                          headers={"Content-Type": types[suffix], "X-Filename": filename})
