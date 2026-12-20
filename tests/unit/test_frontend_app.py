import subprocess
import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest


def test_member_choices_include_later_pages():
    from frontend.users import list_members

    class Client:
        def request(self, method, path, **kwargs):
            if kwargs["params"].get("after"):
                return {"members": [{"user_id": "second"}], "next_after": None}
            return {"members": [{"user_id": "first"}], "next_after": "next"}

    assert [item["user_id"] for item in list_members(Client(), "workspace")] == ["first", "second"]


def test_screen_starts_without_project_on_python_path(tmp_path):
    script = Path(__file__).resolve().parents[2] / "frontend" / "app.py"
    code = (
        "from streamlit.testing.v1 import AppTest; "
        f"a=AppTest.from_file({str(script)!r}, default_timeout=30); "
        "a.secrets['frontend']={'mode':'auth0','api_url':'https://api.example'}; "
        "a.run(); assert not a.exception, str(a.exception)"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True,
                            timeout=60, check=False)
    assert result.returncode == 0, result.stderr


def test_signed_out_user_sees_sign_in():
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.run()
    assert not app.exception
    assert any(button.label == "Sign in" for button in app.button)
    assert app.title[0].value == "Talk to Doc"


def test_local_mode_does_not_ask_for_auth0_login(monkeypatch):
    from frontend.api import APIClient

    monkeypatch.setattr(APIClient, "request", lambda *a, **kw: {"documents": [], "next_after": None})
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://127.0.0.1:8000", "local_api_key": "test-key"}
    app.run()
    assert not app.exception
    assert not any(button.label == "Sign in" for button in app.button)


def test_missing_configuration_shows_a_helpful_error():
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://127.0.0.1:8000"}
    app.run()
    assert not app.exception
    assert app.error


def test_local_user_can_choose_a_document_and_ask(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}],
                    "next_after": None}
        if path == "/search":
            assert kwargs["json"] == {"document_id": "doc-1", "query": "What is it?"}
            return {"answer": "A guide.", "citations": [{"page": 1}]}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://127.0.0.1:8000", "local_api_key": "test-key"}
    app.run()
    assert not app.exception
    assert [item.value for item in app.header] == ["Documents", "Chat"]
    assert app.get("divider")
    assert "Guide" in app.selectbox[0].options
    app.selectbox[0].select("doc-1").run()
    app.text_input[0].input("What is it?")
    app.button(key="ask").click().run()
    assert not app.exception
    assert any("A guide." in item.value for item in app.markdown)


def test_chat_defaults_to_workspace_on_a_page_without_ready_files(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/documents":
            return {"documents": [], "next_after": "later"}
        assert path == "/search/workspace"
        assert kwargs["json"] == {"query": "What are the rules?"}
        return {"status": "answered", "answer": "Both rules apply.", "citations": [
            {"source_name": "guide.pdf", "page_numbers": [2]},
            {"source_name": "policy.txt", "page_numbers": []},
        ]}

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://127.0.0.1:8000", "local_api_key": "test-key"}
    app.run()
    assert app.selectbox[0].options[0] == "All readable documents"
    app.text_input[0].input("What are the rules?")
    app.button(key="ask").click().run()
    assert not app.exception
    assert any("guide.pdf" in item.value and "2" in item.value for item in app.text)
    assert any(item.value == "policy.txt" for item in app.text)


def test_empty_document_list_has_clear_message(monkeypatch):
    from frontend.api import APIClient

    monkeypatch.setattr(APIClient, "request", lambda *a, **kw: {"documents": [], "next_after": None})
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://localhost:8000", "local_api_key": "test-key"}
    app.run()
    assert not app.exception
    assert any("No documents" in item.value for item in app.info)


def test_empty_workspace_offers_file_upload(monkeypatch):
    import streamlit as st

    from frontend.api import APIClient

    uploader_options = {}
    original_file_uploader = st.file_uploader

    def capture_file_uploader(*args, **kwargs):
        uploader_options.update(kwargs)
        return original_file_uploader(*args, **kwargs)

    monkeypatch.setattr(st, "file_uploader", capture_file_uploader)
    monkeypatch.setattr(APIClient, "request", lambda *a, **kw: {"documents": [], "next_after": None})
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://localhost:8000", "local_api_key": "test-key"}
    app.run()
    assert not app.exception
    assert app.get("file_uploader")
    assert uploader_options["max_upload_size"] == 10


def test_signed_in_user_sees_only_their_workspaces(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"workspaces": [{"workspace_id": "one", "name": "First"},
                                   {"workspace_id": "two", "name": "Second"}]}
        assert path == "/documents"
        assert kwargs["workspace"] in {"one", "two"}
        return {"documents": [], "next_after": None}

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    assert not app.exception
    assert app.selectbox[0].options == ["First", "Second"]


def test_unready_document_is_visible_but_cannot_be_searched(monkeypatch):
    from frontend.api import APIClient

    monkeypatch.setattr(APIClient, "request", lambda *a, **kw: {
        "documents": [{"document_id": "doc-1", "title": "Processing guide", "published_version_id": None}],
        "next_after": None,
    })
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://localhost:8000", "local_api_key": "test-key"}
    app.run()
    assert any("Processing guide" in item.value for item in app.text)
    assert not app.selectbox


def test_answer_shows_loading_message_during_request(monkeypatch):
    from contextlib import contextmanager

    import streamlit as st

    from frontend.api import APIClient

    active = []

    @contextmanager
    def spinner(message, **kwargs):
        active.append(message)
        try:
            yield
        finally:
            active.pop()

    def request(self, method, path, **kwargs):
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}],
                    "next_after": None}
        assert active == ["Finding an answer..."]
        return {"answer": "Yes", "citations": []}

    monkeypatch.setattr(st, "spinner", spinner)
    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://localhost:8000", "local_api_key": "test-key"}
    app.run()
    app.text_input[0].input("Question")
    app.button(key="ask").click().run()
    assert not app.exception
    assert any("Yes" in item.value for item in app.markdown)


def test_finished_background_job_stops_refreshing(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/jobs/job-1":
            return {"status": "SUCCEEDED"}
        return {"documents": [], "next_after": None}

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://localhost:8000", "local_api_key": "test-key"}
    app.session_state["document_scope"] = "local"
    app.session_state["document_after"] = None
    app.session_state["upload_job"] = "job-1"
    app.run()
    assert not app.exception
    assert app.session_state["upload_job"] is None
    assert any("ready" in item.value.lower() for item in app.success)


def test_invited_user_can_accept_before_they_have_a_workspace(monkeypatch):
    from frontend.api import APIClient, APIError

    accepted = []
    def request(self, method, path, **kwargs):
        if path == "/invitations/accept":
            accepted.append(kwargs["json"]["secret"])
            return {"workspace_id": "new"}
        if path == "/me" and not accepted:
            raise APIError("Sign in again.", 401)
        if path == "/me":
            return {"workspaces": [{"workspace_id": "new", "name": "New", "role": "MEMBER"}]}
        return {"documents": [], "next_after": None}

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    assert any(item.label == "Accept an invitation" for item in app.sidebar.expander)
    app.text_input(key="invitation_secret").input("one-use-secret")
    app.button(key="accept_invitation").click().run()
    assert not app.exception
    assert accepted == ["one-use-secret"]
    assert app.selectbox[0].options == ["New"]


def test_rejected_invitation_shows_safe_next_steps(monkeypatch):
    from frontend.api import APIClient, APIError

    def request(self, method, path, **kwargs):
        if path == "/invitations/accept":
            raise APIError("The request could not be completed.", 400)
        raise APIError("Sign in again.", 401)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    app.text_input(key="invitation_secret").input("fake-invitation-code")
    app.button(key="accept_invitation").click().run()
    assert not app.exception
    message = app.error[0].value.lower()
    assert "verified" in message and "email" in message and "code" in message
    assert "fake-invitation-code" not in message


def test_rejected_invitation_highlights_unverified_signed_in_email(monkeypatch):
    from frontend.api import APIClient, APIError

    def request(self, method, path, **kwargs):
        if path == "/invitations/accept":
            raise APIError("The request could not be completed.", 400)
        raise APIError("Sign in again.", 401)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "email_verified": False, "tokens": {"access": "test-token"}}
    app.run()
    app.text_input(key="invitation_secret").input("fake-invitation-code")
    app.button(key="accept_invitation").click().run()
    assert not app.exception
    assert "your email is not verified" in app.error[0].value.lower()


def test_signed_in_user_with_unverified_email_sees_verification_prompt(monkeypatch):
    from frontend.api import APIClient, APIError

    def request(self, method, path, **kwargs):
        raise APIError("Sign in again.", 401)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "email_verified": False, "tokens": {"access": "test-token"}}
    app.run()
    assert not app.exception
    assert any("verify your email" in item.value.lower() for item in app.warning)


def test_admin_can_create_an_invitation(monkeypatch):
    from frontend.api import APIClient

    created = []
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [], "next_after": None}
        if path == "/workspaces/one/invitations":
            created.append(kwargs["json"])
            return {"secret": "share-privately", "invitation_id": "invite-1", "expires_at": "soon"}
        return {"documents": [], "next_after": None}

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    app.text_input(key="invite_email").input("person@example.com")
    app.button(key="create_invitation").click().run()
    assert not app.exception
    assert created == [{"email": "person@example.com", "role": "MEMBER"}]
    assert any("share-privately" in item.value for item in app.code)


def test_document_admin_can_grant_access(monkeypatch):
    from frontend.api import APIClient

    grants = []
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [{"user_id": "12345678-1234-1234-1234-123456789abc", "email": "person@example.com", "role": "MEMBER"}], "next_after": None}
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}],
                    "next_after": None}
        if path == "/documents/doc-1/access":
            return {"grants": [], "next_after": None}
        if path == "/documents/doc-1/access/12345678-1234-1234-1234-123456789abc":
            grants.append(kwargs["json"])
            return None
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    app.sidebar.selectbox(key="access_document").select("doc-1").run()
    assert not any(item.label == "Permission" for item in app.sidebar.selectbox)
    app.button(key="grant_access").click().run()
    assert not app.exception
    assert grants == [{"permission": "READ"}]


def test_document_access_can_show_next_page(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [{"user_id": "first", "email": "first@example.com", "role": "MEMBER"},
                                {"user_id": "second", "email": "second@example.com", "role": "MEMBER"}], "next_after": None}
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}],
                    "next_after": None}
        if path == "/documents/doc-1/access":
            after = kwargs.get("params", {}).get("after")
            return {"grants": [{"user_id": "second" if after else "first", "permission": "READ"}],
                    "next_after": None if after else "cursor"}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    app.sidebar.selectbox(key="access_document").select("doc-1").run()
    next_button = next(button for button in app.button if button.label == "Next access page")
    next_button.click().run()
    assert not app.exception
    assert any("second@example.com" in item.value for item in app.text)


def test_access_list_updates_after_grant_and_removal(monkeypatch):
    from frontend.api import APIClient

    target = "12345678-1234-1234-1234-123456789abc"
    grants = []
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [{"user_id": "12345678-1234-1234-1234-123456789abc", "email": "person@example.com", "role": "MEMBER"}], "next_after": None}
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}],
                    "next_after": None}
        if path == "/documents/doc-1/access":
            return {"grants": list(grants), "next_after": None}
        if path == f"/documents/doc-1/access/{target}":
            if method == "PUT":
                grants.append({"user_id": target, "permission": "READ"})
            else:
                grants.clear()
            return None
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    app.sidebar.selectbox(key="access_document").select("doc-1").run()
    app.button(key="grant_access").click().run()
    assert any("person@example.com" in item.value for item in app.text)
    next(button for button in app.button if button.label == "Remove access").click().run()
    assert not any("person@example.com" in item.value for item in app.text)


def test_member_list_updates_after_removal(monkeypatch):
    from frontend.api import APIClient

    members = [{"user_id": "person-1", "email": "person@example.com", "role": "MEMBER"}]
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members" and method == "GET":
            return {"members": list(members), "next_after": None}
        if path == "/workspaces/one/members/person-1" and method == "PATCH":
            assert kwargs["json"]["is_active"] is False
            members.clear()
            return {"status": "updated"}
        if path == "/documents":
            return {"documents": [], "next_after": None}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "test-token"}}
    app.run()
    next(button for button in app.button if button.label == "Remove member").click().run()
    assert not app.exception
    assert not any(select.label == "Member" for select in app.selectbox)


def test_member_sees_filename_and_status_without_admin_controls(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"user_id": "self", "workspaces": [{"workspace_id": "one", "name": "First", "role": "MEMBER"}]}
        assert path == "/documents"
        return {"documents": [{"document_id": "doc-1", "title": "Report", "original_filename": "Report.final.pdf",
                               "status": "PROCESSING", "published_version_id": "v1"}], "next_after": None}

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "name": "Alex", "email": "alex@example.com", "tokens": {"access": "token"}}
    app.run()
    assert not app.exception
    assert not app.get("file_uploader")
    assert not app.toggle
    assert not any(item.label == "Document access" for item in app.sidebar.expander)
    assert not any(item.label == "Workspace name" for item in app.text_input)
    assert any("Report.final.pdf" in item.value for item in app.text)
    assert any("processing" in item.value.lower() for item in app.caption)
    assert not any("Alex" in item.value for item in app.sidebar.markdown)
    assert any("alex@example.com" in item.value for item in app.sidebar.caption)
    assert not any(item.label == "Delete" for item in app.button)


def test_admin_can_confirm_document_delete(monkeypatch):
    from frontend.api import APIClient

    deleted = []

    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"user_id": "admin", "workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [], "next_after": None}
        if path == "/documents" and method == "GET":
            documents = [] if deleted else [{"document_id": "doc-1", "title": "Guide",
                                             "published_version_id": "v1"}]
            return {"documents": documents, "next_after": None}
        if path == "/documents/doc-1" and method == "DELETE":
            deleted.append(kwargs["workspace"])
            return None
        raise AssertionError((method, path))

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "token"}}
    app.run()

    assert not app.exception
    assert any(button.label == "Delete" for button in app.button)
    app.button(key="delete_document_doc-1").click().run()
    assert not deleted
    assert any("Delete Guide?" in warning.value for warning in app.warning)

    app.button(key="cancel_delete_document").click().run()
    assert not deleted
    app.button(key="delete_document_doc-1").click().run()
    app.button(key="confirm_delete_document").click().run()

    assert not app.exception
    assert deleted == ["one"]
    assert any("Document deleted." in item.value for item in app.success)


def test_admin_sidebar_and_sharing_use_other_members_emails(monkeypatch):
    from frontend.api import APIClient

    target = "12345678-1234-1234-1234-123456789abc"
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"user_id": "self", "workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [{"user_id": "self", "email": "self@example.com", "role": "ADMIN"},
                                {"user_id": target, "email": "other@example.com", "role": "MEMBER"}], "next_after": None}
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}], "next_after": None}
        if path == "/documents/doc-1/access":
            return {"grants": [], "next_after": None}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "name": "Admin", "email": "self@example.com", "tokens": {"access": "token"}}
    app.run()
    assert not app.exception
    assert {"Manage people", "Members"} <= {item.label for item in app.sidebar.expander}
    assert next(item for item in app.sidebar.selectbox if item.label == "Member").options == ["other@example.com"]
    assert any(item.label == "Document access" for item in app.sidebar.expander)
    assert not app.sidebar.toggle
    app.sidebar.selectbox(key="access_document").select("doc-1").run()
    assert app.sidebar.selectbox(key="access_user").options == ["other@example.com"]
    assert next(item for item in app.button if item.label == "Remove member").proto.type == "primary"
    assert next(item for item in app.button if item.label == "Remove access").proto.type == "primary"


def test_admin_can_rename_workspace(monkeypatch):
    from frontend.api import APIClient

    name = ["First"]
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"user_id": "self", "workspaces": [{"workspace_id": "one", "name": name[0], "role": "ADMIN"}]}
        if path == "/workspaces/one" and method == "PATCH":
            name[0] = kwargs["json"]["name"]
            return {"name": name[0]}
        if path == "/workspaces/one/members":
            return {"members": [], "next_after": None}
        if path == "/documents":
            return {"documents": [], "next_after": None}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "token"}}
    app.run()
    app.text_input(key="workspace_name").input("New name")
    app.button(key="save_workspace_name").click().run()
    assert not app.exception
    assert app.selectbox[0].options == ["New name"]


def test_admin_selects_access_document_separately_from_chat(monkeypatch):
    from frontend.api import APIClient

    requested = []
    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"user_id": "self", "workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [], "next_after": None}
        if path == "/documents":
            if kwargs.get("params", {}).get("after"):
                return {"documents": [{"document_id": "doc-2", "title": "Second", "original_filename": "Second.pdf",
                                       "published_version_id": None}], "next_after": None}
            return {"documents": [{"document_id": "doc-1", "title": "First", "original_filename": "First.pdf",
                                   "published_version_id": "v1"}], "next_after": "next"}
        if path.startswith("/documents/") and path.endswith("/access"):
            requested.append(path)
            return {"grants": [], "next_after": None}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "tokens": {"access": "token"}}
    app.run()
    assert not app.sidebar.toggle
    picker = app.sidebar.selectbox(key="access_document")
    assert picker.options == ["First.pdf", "Second.pdf"]
    chat_picker = next(item for item in app.main.selectbox if item.label == "Search in")
    assert chat_picker.value == "all"
    assert chat_picker.options == ["All readable documents", "First.pdf"]
    chat_picker.select("doc-1").run()
    app.sidebar.selectbox(key="access_document").select("doc-2").run()
    assert requested[-1] == "/documents/doc-2/access"
    assert next(item for item in app.main.selectbox if item.label == "Search in").value == "doc-1"


def test_document_access_list_shows_emails_not_ids(monkeypatch):
    from frontend.api import APIClient

    def request(self, method, path, **kwargs):
        if path == "/me":
            return {"user_id": "self", "workspaces": [{"workspace_id": "one", "name": "First", "role": "ADMIN"}]}
        if path == "/workspaces/one/members":
            return {"members": [{"user_id": "self", "email": None, "role": "ADMIN"},
                                {"user_id": "other", "email": "person@example.com", "role": "MEMBER"},
                                {"user_id": "missing", "email": None, "role": "MEMBER"}], "next_after": None}
        if path == "/documents":
            return {"documents": [{"document_id": "doc-1", "title": "Guide", "published_version_id": "v1"}], "next_after": None}
        if path == "/documents/doc-1/access":
            return {"grants": [{"user_id": "self", "permission": "ADMIN"}, {"user_id": "other", "permission": "READ"},
                               {"user_id": "missing", "permission": "READ"}], "next_after": None}
        raise AssertionError(path)

    monkeypatch.setattr(APIClient, "request", request)
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "auth0", "api_url": "https://api.example"}
    app.user = {"is_logged_in": True, "email": "admin@example.com", "tokens": {"access": "token"}}
    app.run()
    app.sidebar.selectbox(key="access_document").select("doc-1").run()
    rows = [item.value for item in app.sidebar.text]
    assert "admin@example.com: ADMIN" in rows
    assert "person@example.com: READ" in rows
    assert "Email unavailable: READ" in rows
    assert not any("other:" in row or "missing:" in row for row in rows)




def test_admin_can_retry_and_replace_from_document_list(monkeypatch):
    from types import SimpleNamespace

    import streamlit as st

    from frontend.api import APIClient

    posts = []
    item = {"document_id": "doc-1", "title": "Travel", "published_version_id": "v1",
            "published_filename": "travel-old.txt", "original_filename": "travel-update.txt", "status": "FAILED"}

    def request(self, method, path, **kwargs):
        if path == "/documents":
            return {"documents": [item], "next_after": None}
        assert method == "POST"
        posts.append((path, kwargs.get("content")))
        return {"status": "READY"}

    monkeypatch.setattr(APIClient, "request", request)
    monkeypatch.setattr(st, "file_uploader", lambda label, **kwargs: (
        SimpleNamespace(name="replacement.txt", getvalue=lambda: b"New policy")
        if label == "Choose a replacement file" else None))
    app = AppTest.from_file("../../frontend/app.py", default_timeout=20)
    app.secrets["frontend"] = {"mode": "local", "api_url": "http://localhost:8000", "local_api_key": "test-key"}
    app.run()
    assert not app.exception
    assert "travel-old.txt" in app.selectbox[0].options
    app.button(key="retry_document_doc-1").click().run()
    assert posts == [("/documents/doc-1/retry", None)]
    app.button(key="replace_document_doc-1").click().run()
    app.button(key="submit_replacement_doc-1").click().run()
    assert not app.exception
    assert posts == [("/documents/doc-1/retry", None), ("/documents/doc-1/versions", b"New policy")]
