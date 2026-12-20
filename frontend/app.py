import sys
from pathlib import Path

import streamlit as st

# Streamlit starts this file with the frontend directory on the import path.
project_root = str(Path(__file__).resolve().parent.parent)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from frontend.api import APIClient, APIError, upload_document
from frontend.users import list_members, show_document_access, show_workspace_admin

st.set_page_config(page_title="Talk to Doc", page_icon="📄")
st.title("Talk to Doc")

try:
    config = st.secrets["frontend"]
    mode = config["mode"]
    api_url = config["api_url"]
    if mode not in ("local", "auth0"):
        raise ValueError
    if mode == "local":
        client = APIClient(api_url, local_key=config["local_api_key"])
        workspace = None
        is_admin = True
    else:
        if not st.user.get("is_logged_in", False):
            st.write("Sign in to access your documents.")
            if st.button("Sign in"):
                st.login("auth0")
            st.stop()
        if st.user.get("email"):
            st.sidebar.caption(st.user.get("email"))
        if st.sidebar.button("Sign out"):
            st.logout()
        token = st.user.tokens.get("access")
        if not token:
            st.error("Sign-in did not provide an access token. Please sign in again.")
            st.stop()
        client = APIClient(api_url, token=token)
        if st.user.get("email_verified") is False:
            st.warning("Please verify your email using the message from Auth0. "
                       "After verifying, sign out and sign in again to refresh your account status.")
        with st.sidebar.expander("Accept an invitation"):
            with st.form("accept_form", clear_on_submit=True):
                secret = st.text_input("Invitation code", type="password", key="invitation_secret")
                accept = st.form_submit_button("Accept invitation", key="accept_invitation")
            if accept:
                try:
                    with st.spinner("Accepting invitation..."):
                        client.request("POST", "/invitations/accept", json={"secret": secret})
                    st.success("Invitation accepted.")
                except APIError as error:
                    if error.status == 400:
                        if st.user.get("email_verified") is False:
                            st.error("Your email is not verified in this sign-in session. Open the verification "
                                     "email, then sign out and sign in again. Check that your invitation code is current.")
                        else:
                            st.error("The invitation could not be accepted. Check that your email is verified and "
                                     "matches the invitation. Make sure the code is current and unused.")
                    else:
                        st.error(str(error))
        try:
            user = client.request("GET", "/me")
        except APIError as error:
            if error.status == 401:
                st.info("Accept an invitation to join a workspace, or sign in again.")
                st.stop()
            raise
        workspaces = user["workspaces"]
        if not workspaces:
            st.info("You do not belong to a workspace yet.")
            st.stop()
        choices = {str(item["workspace_id"]): item["name"] for item in workspaces}
        workspace = st.sidebar.selectbox("Workspace", list(choices), format_func=choices.get)
        is_admin = next(item for item in workspaces if str(item["workspace_id"]) == workspace).get("role") == "ADMIN"
        if is_admin:
            members = list_members(client, workspace)
            show_workspace_admin(client, workspace, user.get("user_id"), members, choices[workspace])
except (KeyError, ValueError):
    st.error("The frontend settings are missing or invalid. Check the setup instructions.")
    st.stop()
except APIError as error:
    st.error(str(error))
    st.stop()

st.header("Documents")
scope = workspace or "local"
if st.session_state.get("document_scope") != scope:
    st.session_state.document_scope = scope
    st.session_state.document_after = None
    st.session_state.upload_job = None
    st.session_state.job_notice = None
    st.session_state.job_paused = False
    st.session_state.delete_confirmation_id = None
    st.session_state.replacement_document_id = None
    st.session_state.document_notice = None
if st.session_state.get("document_notice"):
    st.success(st.session_state.document_notice)


def track_upload(result, *, refresh_documents=False):
    st.session_state.upload_job = result.get("job_id")
    st.session_state.job_paused = False
    st.session_state.job_notice = None
    st.session_state.refresh_documents = refresh_documents


if is_admin:
    uploaded = st.file_uploader("Choose a file", type=["pdf", "docx", "txt", "html", "htm"],
                               max_upload_size=10)
    if st.button("Upload", disabled=uploaded is None):
        try:
            with st.spinner("Uploading and processing your document..."):
                result = upload_document(client, uploaded.name, uploaded.getvalue(), workspace=workspace)
            track_upload(result)
            st.success("Upload received. Status: " + result["status"])
        except (APIError, ValueError) as error:
            st.error(str(error))
if st.session_state.get("job_notice"):
    kind, message = st.session_state.job_notice
    (st.success if kind == "success" else st.error)(message)
if st.session_state.get("upload_job"):
    if st.session_state.get("job_paused"):
        st.warning("Could not check the upload status.")
        if st.button("Retry status check"):
            st.session_state.job_paused = False
            st.rerun()
    else:
        @st.fragment(run_every="5s")
        def show_upload_status():
            if not st.session_state.get("upload_job"):
                if st.session_state.get("job_notice"):
                    kind, message = st.session_state.job_notice
                    (st.success if kind == "success" else st.error)(message)
                return
            if st.session_state.get("job_paused"):
                st.warning("Could not check the upload status.")
                if st.button("Retry status check"):
                    st.session_state.job_paused = False
                    st.rerun()
                return
            try:
                job = client.request("GET", f"/jobs/{st.session_state.upload_job}", workspace=workspace)
                status = job["status"]
                if status in ("SUCCEEDED", "FAILED", "CANCELLED"):
                    st.session_state.upload_job = None
                    st.session_state.job_notice = (("success", "Your document is ready.") if status == "SUCCEEDED"
                                                   else ("error", "Document processing did not finish."))
                    if st.session_state.get("refresh_documents"):
                        st.rerun()
                    kind, message = st.session_state.job_notice
                    (st.success if kind == "success" else st.error)(message)
                else:
                    st.info("Upload status: " + ("Waiting" if status == "PENDING" else "Processing"))
            except APIError:
                st.session_state.job_paused = True
                st.warning("Could not check the upload status. You can retry shortly.")
        show_upload_status()
try:
    params = {"after": st.session_state.document_after} if st.session_state.document_after else {}
    page = client.request("GET", "/documents", workspace=workspace, params=params)
    documents = page["documents"]
    if not documents:
        st.info("No documents on this page." + (" Upload one to get started." if is_admin else ""))
    for item in documents:
        document_id = item["document_id"]
        status = item.get("status") or ("READY" if item["published_version_id"] else "NOT READY")
        name, state, *actions = st.columns([4, 2, 2] if is_admin else [4, 2])
        name.text(item.get("original_filename") or item["title"])
        state.caption(status.replace("_", " ").title())
        if item["published_version_id"] and status != "READY":
            name.caption(f"Still searchable: {item.get('published_filename') or item['title']}")
        if is_admin and actions[0].button("Delete", key=f"delete_document_{document_id}"):
            st.session_state.delete_confirmation_id = document_id
            st.rerun()
        if is_admin and status in ("READY", "FAILED", "CANCELLED"):
            if actions[0].button("Replace file", key=f"replace_document_{document_id}"):
                st.session_state.replacement_document_id = document_id
            if status == "FAILED" and actions[0].button("Retry upload", key=f"retry_document_{document_id}"):
                try:
                    result = client.request("POST", f"/documents/{document_id}/retry", workspace=workspace)
                    track_upload(result, refresh_documents=True)
                    st.session_state.document_notice = "Upload retry started."
                    st.rerun()
                except APIError as error:
                    st.error(str(error))
            if st.session_state.get("replacement_document_id") == document_id:
                replacement = st.file_uploader("Choose a replacement file", type=["pdf", "docx", "txt", "html", "htm"],
                                               max_upload_size=10, key=f"replacement_file_{document_id}")
                submit, cancel_replacement = st.columns(2)
                if submit.button("Upload replacement", key=f"submit_replacement_{document_id}",
                                 disabled=replacement is None):
                    try:
                        result = upload_document(client, replacement.name, replacement.getvalue(),
                                                 workspace=workspace, document_id=document_id)
                        track_upload(result, refresh_documents=True)
                        st.session_state.replacement_document_id = None
                        st.session_state.document_notice = "Replacement uploaded."
                        st.rerun()
                    except (APIError, ValueError) as error:
                        st.error(str(error))
                if cancel_replacement.button("Cancel replacement", key=f"cancel_replacement_{document_id}"):
                    st.session_state.replacement_document_id = None
                    st.rerun()
        if st.session_state.get("delete_confirmation_id") == document_id:
            st.warning(f"Delete {item.get('original_filename') or item['title']}? This hides it now. "
                       "Search data and stored files are removed after cleanup.")
            confirm, cancel = st.columns(2)
            if confirm.button("Confirm delete", key="confirm_delete_document"):
                try:
                    client.request("DELETE", f"/documents/{document_id}", workspace=workspace)
                    st.session_state.delete_confirmation_id = None
                    st.session_state.document_notice = "Document deleted."
                    st.rerun()
                except APIError as error:
                    st.error(str(error))
            if cancel.button("Cancel", key="cancel_delete_document"):
                st.session_state.delete_confirmation_id = None
                st.rerun()
    if page["next_after"] and st.button("Next page"):
        st.session_state.document_after = page["next_after"]
        st.rerun()
    if st.session_state.document_after and st.button("First page"):
        st.session_state.document_after = None
        st.rerun()
    ready = {item["document_id"]: item.get("published_filename") or item.get("original_filename") or item["title"]
             for item in documents if item["published_version_id"]}
    if mode == "auth0" and is_admin:
        with st.sidebar.expander("Document access"):
            # Access management includes documents beyond the current list page.
            access_page = page if not st.session_state.document_after else client.request(
                "GET", "/documents", workspace=workspace, params={})
            access_documents = list(access_page["documents"])
            seen = set()
            while access_page["next_after"]:
                cursor = access_page["next_after"]
                if cursor in seen:
                    raise APIError("Could not load all documents.")
                seen.add(cursor)
                access_page = client.request("GET", "/documents", workspace=workspace, params={"after": cursor})
                access_documents.extend(access_page["documents"])
            access_choices = {item["document_id"]: item.get("original_filename") or item["title"]
                              for item in access_documents}
            if access_choices:
                access_document = st.selectbox("Document", list(access_choices), format_func=access_choices.get,
                                               key="access_document", index=None, placeholder="Choose a document")
                if access_document:
                    show_document_access(client, workspace, access_document, members, user.get("user_id"))
            else:
                st.info("No documents to manage yet.")
    st.divider()
    st.header("Chat")
    if ready or page["next_after"] or st.session_state.document_after:
        chat_scopes = {"all": "All readable documents", **ready}
        document = st.selectbox("Search in", list(chat_scopes), format_func=chat_scopes.get, key=f"chat_{scope}")
        question = st.text_input("Ask a question")
        if st.button("Ask", key="ask"):
            if not question.strip():
                st.warning("Enter a question first.")
            else:
                with st.spinner("Finding an answer..."):
                    if document == "all":
                        result = client.request("POST", "/search/workspace", workspace=workspace,
                                                json={"query": question.strip()})
                    else:
                        result = client.request("POST", "/search", workspace=workspace,
                                                json={"document_id": document, "query": question.strip()})
                if result["answer"]:
                    st.markdown(result["answer"])
                    if result["citations"]:
                        st.write("Sources")
                        for citation in result["citations"]:
                            pages = citation.get("page_numbers") or []
                            page_label = f" (pages {', '.join(map(str, pages))})" if pages else ""
                            st.text(citation.get("source_name", "Document") + page_label)
                elif result.get("status") == "no_readable_documents":
                    st.info("No readable documents are ready to search yet.")
                elif document == "all":
                    st.info("No answer was found in your readable documents.")
                else:
                    st.info("No answer was found in this document.")
    elif documents:
        st.info("No documents are ready to search yet.")
except APIError as error:
    st.error(str(error))
