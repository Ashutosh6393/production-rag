import sys
from pathlib import Path

import streamlit as st

# Streamlit starts this file with the frontend directory on the import path.
project_root = str(Path(__file__).resolve().parent.parent)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from frontend.api import APIClient, APIError, upload_document

st.set_page_config(page_title="Document search", page_icon="📄")
st.title("Document search")

try:
    config = st.secrets["frontend"]
    mode = config["mode"]
    api_url = config["api_url"]
    if mode not in ("local", "auth0"):
        raise ValueError
    if mode == "local":
        client = APIClient(api_url, local_key=config["local_api_key"])
        workspace = None
    else:
        if not st.user.get("is_logged_in", False):
            st.write("Sign in to access your documents.")
            if st.button("Sign in"):
                st.login("auth0")
            st.stop()
        if st.sidebar.button("Sign out"):
            st.logout()
        token = st.user.tokens.get("access")
        if not token:
            st.error("Sign-in did not provide an access token. Please sign in again.")
            st.stop()
        client = APIClient(api_url, token=token)
        user = client.request("GET", "/me")
        workspaces = user["workspaces"]
        if not workspaces:
            st.info("You do not belong to a workspace yet.")
            st.stop()
        choices = {str(item["workspace_id"]): item["name"] for item in workspaces}
        workspace = st.sidebar.selectbox("Workspace", list(choices), format_func=choices.get)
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
uploaded = st.file_uploader("Choose a file", type=["pdf", "docx", "txt", "html", "htm"])
if st.button("Upload", disabled=uploaded is None):
    try:
        result = upload_document(client, uploaded.name, uploaded.getvalue(), workspace=workspace)
        st.session_state.upload_job = result.get("job_id")
        st.success("Upload received. Status: " + result["status"])
    except (APIError, ValueError) as error:
        st.error(str(error))
if st.session_state.get("upload_job") and st.button("Check upload status"):
    try:
        job = client.request("GET", f"/jobs/{st.session_state.upload_job}", workspace=workspace)
        st.info("Upload status: " + job["status"])
    except APIError as error:
        st.error(str(error))
try:
    params = {"after": st.session_state.document_after} if st.session_state.document_after else {}
    page = client.request("GET", "/documents", workspace=workspace, params=params)
    documents = page["documents"]
    if not documents:
        st.info("No documents on this page. Upload one to get started.")
    for item in documents:
        st.write(item["title"] + (" — ready" if item["published_version_id"] else " — not ready"))
    ready = {item["document_id"]: item["title"] for item in documents if item["published_version_id"]}
    if ready:
        document = st.selectbox("Choose a document", list(ready), format_func=ready.get)
        question = st.text_input("Ask a question")
        if st.button("Ask", key="ask"):
            if not question.strip():
                st.warning("Enter a question first.")
            else:
                result = client.request("POST", "/search", workspace=workspace,
                                        json={"document_id": document, "query": question.strip()})
                if result["answer"]:
                    st.markdown(result["answer"])
                    if result["citations"]:
                        st.write("Sources")
                        st.json(result["citations"])
                else:
                    st.info("No answer was found in this document.")
    elif documents:
        st.info("No documents are ready to search yet.")
    if page["next_after"] and st.button("Next page"):
        st.session_state.document_after = page["next_after"]
        st.rerun()
    if st.session_state.document_after and st.button("First page"):
        st.session_state.document_after = None
        st.rerun()
except APIError as error:
    st.error(str(error))
