from uuid import UUID

import streamlit as st

from frontend.api import APIError


def show_workspace_admin(client, workspace):
    if st.session_state.get("member_scope") != workspace:
        st.session_state.member_scope = workspace
        st.session_state.member_after = None
        st.session_state.member_notice = None
    with st.expander("Manage people"):
        if st.session_state.get("member_notice"):
            st.success(st.session_state.pop("member_notice"))
        with st.form("invite_form", clear_on_submit=True):
            email = st.text_input("Email address", key="invite_email")
            role = st.selectbox("Invitation role", ["MEMBER", "ADMIN"])
            create = st.form_submit_button("Create invitation", key="create_invitation")
        if create:
            try:
                with st.spinner("Creating invitation..."):
                    result = client.request("POST", f"/workspaces/{workspace}/invitations", workspace=workspace,
                                            json={"email": email.strip(), "role": role})
                st.write("Share this code privately. It will only be shown now.")
                st.code(result["secret"])
                st.write("Invitation ID: " + result["invitation_id"])
                st.write("Expires: " + result["expires_at"])
            except APIError as error:
                st.error(str(error))
        with st.form("revoke_form", clear_on_submit=True):
            invitation_id = st.text_input("Invitation ID to cancel")
            revoke = st.form_submit_button("Cancel invitation")
        if revoke:
            try:
                invite_id = str(UUID(invitation_id))
                client.request("DELETE", f"/workspaces/{workspace}/invitations/{invite_id}", workspace=workspace)
                st.success("Invitation cancelled.")
            except ValueError:
                st.error("Enter a valid invitation ID.")
            except APIError as error:
                st.error(str(error))
        try:
            params = {"after": st.session_state.member_after} if st.session_state.member_after else {}
            page = client.request("GET", f"/workspaces/{workspace}/members", workspace=workspace, params=params)
            members = page["members"]
            if members:
                choices = {m["user_id"]: m.get("email") or m.get("display_name") or m["user_id"] for m in members}
                person = st.selectbox("Member", list(choices), format_func=choices.get)
                st.caption("User ID: " + person)
                member = next(m for m in members if m["user_id"] == person)
                new_role = st.selectbox("Member role", ["MEMBER", "ADMIN"],
                                        index=0 if member["role"] == "MEMBER" else 1)
                if st.button("Save member role"):
                    client.request("PATCH", f"/workspaces/{workspace}/members/{person}", workspace=workspace,
                                   json={"role": new_role, "is_active": True})
                    st.session_state.member_notice = "Member updated."
                    st.rerun()
                if st.button("Remove member"):
                    client.request("PATCH", f"/workspaces/{workspace}/members/{person}", workspace=workspace,
                                   json={"role": member["role"], "is_active": False})
                    st.session_state.member_notice = "Member removed."
                    st.rerun()
            if page["next_after"] and st.button("Next members"):
                st.session_state.member_after = page["next_after"]
                st.rerun()
            if st.session_state.member_after and st.button("First members"):
                st.session_state.member_after = None
                st.rerun()
        except APIError as error:
            st.error(str(error))


def show_document_access(client, workspace, document):
    if not st.toggle("Manage document access", key="manage_access"):
        return
    try:
        scope = (workspace, document)
        if st.session_state.get("access_scope") != scope:
            st.session_state.access_scope = scope
            st.session_state.access_after = None
            st.session_state.access_notice = None
        if st.session_state.get("access_notice"):
            st.success(st.session_state.pop("access_notice"))
        params = {"after": st.session_state.access_after} if st.session_state.access_after else {}
        page = client.request("GET", f"/documents/{document}/access", workspace=workspace, params=params)
        st.write("People with access")
        for grant in page["grants"]:
            st.text(f"{grant.get('display_name') or grant['user_id']}: {grant['permission']}")
        if page["next_after"] and st.button("Next access page"):
            st.session_state.access_after = page["next_after"]
            st.rerun()
        if st.session_state.access_after and st.button("First access page"):
            st.session_state.access_after = None
            st.rerun()
        with st.form("access_form", clear_on_submit=True):
            user_id = st.text_input("User ID", key="access_user_id")
            permission = st.selectbox("Permission", ["READ", "WRITE", "ADMIN"])
            grant = st.form_submit_button("Save access", key="grant_access")
            remove = st.form_submit_button("Remove access")
        if grant or remove:
            target = str(UUID(user_id))
            path = f"/documents/{document}/access/{target}"
            if grant:
                client.request("PUT", path, workspace=workspace, json={"permission": permission})
            else:
                client.request("DELETE", path, workspace=workspace)
            st.session_state.access_notice = "Document access updated."
            st.rerun()
    except ValueError:
        st.error("Enter a valid user ID.")
    except APIError as error:
        st.error(str(error))
